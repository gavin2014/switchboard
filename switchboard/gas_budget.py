"""
Backward-compatible per-wallet rolling gas budget API.

This module preserves the historical ``GasBudgetTracker`` interface while
backing it with the unified :class:`switchboard.gas_manager.GasManager`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Optional

from .gas_manager import (
    BudgetExhausted,
    GasLimits as _ManagerGasLimits,
    GasManager,
    ScopeMode,
    WindowMode,
)

SECONDS_PER_HOUR = 3_600
SECONDS_PER_DAY = 86_400


@dataclass(frozen=True)
class GasLimits:
    """Per-wallet gas ceilings. ``None`` disables the corresponding window."""

    per_hour: Optional[int] = None
    per_day: Optional[int] = None

    def _manager_limits(self) -> _ManagerGasLimits:
        return _ManagerGasLimits(per_hour=self.per_hour, per_day=self.per_day)


@dataclass
class BudgetStatus:
    """Snapshot of a wallet's current spend vs. its limits."""

    wallet: str
    limits: GasLimits
    spent_last_hour: int
    spent_last_day: int
    paused: bool

    @property
    def remaining_hour(self) -> Optional[int]:
        if self.limits.per_hour is None:
            return None
        return max(0, self.limits.per_hour - self.spent_last_hour)

    @property
    def remaining_day(self) -> Optional[int]:
        if self.limits.per_day is None:
            return None
        return max(0, self.limits.per_day - self.spent_last_day)


class GasBudgetTracker:
    """Tracks cumulative gas per wallet and enforces rolling-window limits."""

    def __init__(
        self,
        default_limits: GasLimits = GasLimits(),
        clock: Callable[[], float] = time.time,
    ):
        self._manager = GasManager(
            default_limits._manager_limits(),
            window_mode=WindowMode.ROLLING,
            scope_mode=ScopeMode.PER_WALLET,
            clock=clock,
        )

    def set_limits(self, wallet: str, limits: GasLimits) -> None:
        """Override the default limits for ``wallet``."""
        self._manager.set_limits(limits._manager_limits(), scope=wallet)

    def limits_for(self, wallet: str) -> GasLimits:
        limits = self._manager.limits_for(wallet)
        return GasLimits(per_hour=limits.per_hour, per_day=limits.per_day)

    def can_spend(self, wallet: str, estimated_gas: int) -> bool:
        """Return ``True`` if ``estimated_gas`` fits within every active window."""
        return self._manager.can_spend(estimated_gas, scope=wallet)

    def check(self, wallet: str, estimated_gas: int) -> None:
        """Raise :class:`BudgetExhausted` if ``estimated_gas`` cannot be spent."""
        if not self.can_spend(wallet, estimated_gas):
            raise BudgetExhausted(self.status(wallet))

    def record(self, wallet: str, gas_used: int) -> BudgetStatus:
        """Record a post-confirmation gas spend and return the new status."""
        self._manager.record(gas_used, scope=wallet)
        return self.status(wallet)

    def status(self, wallet: str) -> BudgetStatus:
        status = self._manager.status(wallet)
        limits = self.limits_for(wallet)
        return BudgetStatus(
            wallet=wallet,
            limits=limits,
            spent_last_hour=status.spent_hour,
            spent_last_day=status.spent_day,
            paused=status.paused,
        )

    def resume(self, wallet: str) -> None:
        """Manually unpause a wallet."""
        self._manager.resume(wallet)

    def reset(self, wallet: str) -> None:
        """Clear all recorded spend for ``wallet``."""
        self._manager.reset(wallet)
