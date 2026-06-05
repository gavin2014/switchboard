"""Unified gas budget management primitives.

``GasManager`` reconciles the repository's two legacy gas accounting models:

- ``GasBudgetTracker``: per-wallet, rolling hour/day windows.
- ``GasTracker``: global singleton, calendar-aligned hour/day counters.

The unified manager can be configured for either window mode and either scope.
The legacy modules wrap this implementation so existing imports keep working.
"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Deque, Dict, Hashable, Optional, Tuple

SECONDS_PER_HOUR = 3_600
SECONDS_PER_DAY = 86_400
GLOBAL_SCOPE = "__global__"


class WindowMode(str, Enum):
    """How spend windows are reset."""

    ROLLING = "rolling"
    CALENDAR = "calendar"


class ScopeMode(str, Enum):
    """Whether gas is accounted globally or per wallet."""

    GLOBAL = "global"
    PER_WALLET = "per_wallet"


@dataclass(frozen=True)
class GasLimits:
    """Gas ceilings. ``None`` or ``0`` disables the corresponding limit."""

    per_hour: Optional[int] = None
    per_day: Optional[int] = None

    def normalized(self) -> "GasLimits":
        return GasLimits(
            per_hour=None if self.per_hour in (None, 0) else self.per_hour,
            per_day=None if self.per_day in (None, 0) else self.per_day,
        )


@dataclass
class GasStatus:
    """Snapshot of spend and pause state for a scope."""

    scope: str
    limits: GasLimits
    spent_hour: int
    spent_day: int
    paused: bool

    @property
    def remaining_hour(self) -> Optional[int]:
        if self.limits.per_hour is None:
            return None
        return max(0, self.limits.per_hour - self.spent_hour)

    @property
    def remaining_day(self) -> Optional[int]:
        if self.limits.per_day is None:
            return None
        return max(0, self.limits.per_day - self.spent_day)


@dataclass
class _Ledger:
    events: Deque[Tuple[float, int]] = field(default_factory=deque)
    spent_hour: int = 0
    spent_day: int = 0
    last_hour_reset: float = 0.0
    last_day_reset: float = 0.0
    paused: bool = False


class GasManager:
    """Thread-safe gas accounting with configurable window and scope semantics."""

    def __init__(
        self,
        limits: GasLimits = GasLimits(),
        *,
        window_mode: WindowMode | str = WindowMode.ROLLING,
        scope_mode: ScopeMode | str = ScopeMode.PER_WALLET,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._default_limits = limits.normalized()
        self._window_mode = WindowMode(window_mode)
        self._scope_mode = ScopeMode(scope_mode)
        self._clock = clock
        self._lock = threading.RLock()
        self._ledgers: Dict[str, _Ledger] = defaultdict(self._new_ledger)
        self._limits: Dict[str, GasLimits] = {}

    @property
    def window_mode(self) -> WindowMode:
        return self._window_mode

    @property
    def scope_mode(self) -> ScopeMode:
        return self._scope_mode

    def set_limits(self, limits: GasLimits, scope: Hashable | None = None) -> None:
        """Set default limits or an override for a concrete scope."""
        normalized = limits.normalized()
        with self._lock:
            if scope is None:
                self._default_limits = normalized
            else:
                self._limits[self._scope_key(scope)] = normalized
            self._refresh_all_locked()

    def limits_for(self, scope: Hashable | None = None) -> GasLimits:
        key = self._scope_key(scope)
        return self._limits.get(key, self._default_limits)

    def can_spend(self, amount: int, scope: Hashable | None = None) -> bool:
        """Return True if spending ``amount`` would remain within limits."""
        if amount < 0:
            raise ValueError("amount must be non-negative")
        key = self._scope_key(scope)
        with self._lock:
            ledger = self._ledgers[key]
            self._refresh_locked(ledger)
            if ledger.paused:
                return False
            limits = self.limits_for(key)
            return self._within_limits(ledger, limits, extra=amount)

    def check(self, amount: int, scope: Hashable | None = None) -> None:
        if not self.can_spend(amount, scope):
            raise BudgetExhausted(self.status(scope))

    def record(self, amount: int, scope: Hashable | None = None) -> GasStatus:
        """Record confirmed gas spend and return the updated status."""
        if amount < 0:
            raise ValueError("amount must be non-negative")
        key = self._scope_key(scope)
        with self._lock:
            ledger = self._ledgers[key]
            self._refresh_locked(ledger)
            now = self._clock()
            if self._window_mode is WindowMode.ROLLING:
                ledger.events.append((now, amount))
            ledger.spent_hour += amount
            ledger.spent_day += amount
            limits = self.limits_for(key)
            ledger.paused = not self._within_limits(ledger, limits, extra=0, inclusive=True)
            return self._status_locked(key, ledger, limits)

    def status(self, scope: Hashable | None = None) -> GasStatus:
        key = self._scope_key(scope)
        with self._lock:
            ledger = self._ledgers[key]
            self._refresh_locked(ledger)
            return self._status_locked(key, ledger, self.limits_for(key))

    def resume(self, scope: Hashable | None = None) -> None:
        with self._lock:
            self._ledgers[self._scope_key(scope)].paused = False

    def reset(self, scope: Hashable | None = None) -> None:
        with self._lock:
            self._ledgers[self._scope_key(scope)] = self._new_ledger()

    def _scope_key(self, scope: Hashable | None) -> str:
        if self._scope_mode is ScopeMode.GLOBAL:
            return GLOBAL_SCOPE
        if scope is None:
            raise ValueError("scope is required when scope_mode='per_wallet'")
        return str(scope)

    def _new_ledger(self) -> _Ledger:
        now = self._clock()
        return _Ledger(
            last_hour_reset=now,
            last_day_reset=self._calendar_day_start(now),
        )

    def _refresh_all_locked(self) -> None:
        for ledger in self._ledgers.values():
            self._refresh_locked(ledger)

    def _refresh_locked(self, ledger: _Ledger) -> None:
        if self._window_mode is WindowMode.ROLLING:
            self._refresh_rolling_locked(ledger)
        else:
            self._refresh_calendar_locked(ledger)

    def _refresh_rolling_locked(self, ledger: _Ledger) -> None:
        now = self._clock()
        day_cutoff = now - SECONDS_PER_DAY
        hour_cutoff = now - SECONDS_PER_HOUR
        while ledger.events and ledger.events[0][0] <= day_cutoff:
            ledger.events.popleft()
        ledger.spent_day = sum(gas for _, gas in ledger.events)
        ledger.spent_hour = sum(gas for ts, gas in ledger.events if ts > hour_cutoff)

    def _refresh_calendar_locked(self, ledger: _Ledger) -> None:
        now = self._clock()
        day_start = self._calendar_day_start(now)
        if now - ledger.last_hour_reset >= SECONDS_PER_HOUR:
            ledger.spent_hour = 0
            ledger.last_hour_reset = self._calendar_hour_start(now)
        if day_start > ledger.last_day_reset:
            ledger.spent_day = 0
            ledger.last_day_reset = day_start
        ledger.paused = not self._within_limits(ledger, self._default_limits, extra=0, inclusive=True)

    def _within_limits(
        self,
        ledger: _Ledger,
        limits: GasLimits,
        *,
        extra: int,
        inclusive: bool = False,
    ) -> bool:
        hour_total = ledger.spent_hour + extra
        day_total = ledger.spent_day + extra
        if inclusive:
            if limits.per_hour is not None and hour_total >= limits.per_hour:
                return False
            if limits.per_day is not None and day_total >= limits.per_day:
                return False
        else:
            if limits.per_hour is not None and hour_total > limits.per_hour:
                return False
            if limits.per_day is not None and day_total > limits.per_day:
                return False
        return True

    def _status_locked(self, key: str, ledger: _Ledger, limits: GasLimits) -> GasStatus:
        return GasStatus(
            scope=key,
            limits=limits,
            spent_hour=ledger.spent_hour,
            spent_day=ledger.spent_day,
            paused=ledger.paused,
        )

    @staticmethod
    def _calendar_hour_start(ts: float) -> float:
        return ts - (ts % SECONDS_PER_HOUR)

    @staticmethod
    def _calendar_day_start(ts: float) -> float:
        dt = _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc)
        return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class BudgetExhausted(RuntimeError):
    """Raised when a gas spend would exceed configured limits."""
