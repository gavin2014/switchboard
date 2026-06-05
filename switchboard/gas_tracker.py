"""Backward-compatible global calendar gas tracker API."""

from __future__ import annotations

import time
from typing import Callable, Optional

from .gas_manager import GasLimits, GasManager, ScopeMode, WindowMode


class GasBudgetExhaustedError(Exception):
    """
    Custom exception raised for informational purposes when gas budget is exhausted.
    The ``GasTracker`` itself will pause subsequent ``can_send_transaction`` calls,
    but it's up to the caller to handle this immediate exhaustion event.
    """


class GasTracker:
    """
    Tracks global cumulative gas spend and enforces calendar hourly/daily limits.

    The singleton behavior and public methods are preserved for existing callers;
    accounting is delegated to the unified ``GasManager``.
    """

    _instance: Optional["GasTracker"] = None
    _lock = __import__("threading").Lock()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(
        self,
        hourly_limit: int = 0,
        daily_limit: int = 0,
        time_source: Callable[[], float] = time.time,
    ):
        if not hasattr(self, "_initialized"):
            self._manager = GasManager(
                GasLimits(per_hour=hourly_limit, per_day=daily_limit),
                window_mode=WindowMode.CALENDAR,
                scope_mode=ScopeMode.GLOBAL,
                clock=time_source,
            )
            self._hourly_limit = hourly_limit
            self._daily_limit = daily_limit
            self._initialized = True

    def record_gas_usage(self, gas_used: int):
        """Records actual gas used for a confirmed transaction."""
        self._manager.record(gas_used)

    def can_send_transaction(self, estimated_gas_cost: int) -> bool:
        """Checks if a transaction can be sent without exceeding limits."""
        return self._manager.can_spend(estimated_gas_cost)

    def is_paused(self) -> bool:
        """Returns True if the tracker is paused due to budget exhaustion."""
        return self._manager.status().paused

    def set_limits(self, hourly_limit: int = 0, daily_limit: int = 0):
        """Sets new hourly and daily gas limits."""
        self._hourly_limit = hourly_limit
        self._daily_limit = daily_limit
        self._manager.set_limits(GasLimits(per_hour=hourly_limit, per_day=daily_limit))

    def get_current_spent(self) -> tuple[int, int]:
        """Returns current ``(hourly_spent, daily_spent)`` gas totals."""
        status = self._manager.status()
        return status.spent_hour, status.spent_day

    def reset_all(self):
        """Resets all internal counters to zero and unpauses the tracker."""
        self._manager.reset()
