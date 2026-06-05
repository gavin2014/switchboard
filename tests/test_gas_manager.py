from switchboard.gas_manager import GasLimits, GasManager, ScopeMode, WindowMode


class Clock:
    def __init__(self, now=0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def test_rolling_per_wallet_windows_are_independent():
    clock = Clock()
    manager = GasManager(
        GasLimits(per_hour=100, per_day=200),
        window_mode=WindowMode.ROLLING,
        scope_mode=ScopeMode.PER_WALLET,
        clock=clock,
    )

    assert manager.can_spend(60, "wallet-a")
    manager.record(60, "wallet-a")
    assert not manager.can_spend(41, "wallet-a")
    assert manager.can_spend(100, "wallet-b")

    clock.advance(3_601)
    status = manager.status("wallet-a")
    assert status.spent_hour == 0
    assert status.spent_day == 60
    assert manager.can_spend(100, "wallet-a")


def test_calendar_global_resets_at_hour_and_day_boundaries():
    clock = Clock(now=3_500)
    manager = GasManager(
        GasLimits(per_hour=100, per_day=150),
        window_mode=WindowMode.CALENDAR,
        scope_mode=ScopeMode.GLOBAL,
        clock=clock,
    )

    manager.record(90)
    assert not manager.can_spend(11)

    clock.advance(3_601)
    assert manager.status().spent_hour == 0
    assert manager.status().spent_day == 90
    assert manager.can_spend(60)

    manager.record(60)
    assert not manager.can_spend(1)

    clock.advance(86_400)
    status = manager.status()
    assert status.spent_hour == 0
    assert status.spent_day == 0
    assert manager.can_spend(99)


def test_per_scope_limit_override():
    manager = GasManager(
        GasLimits(per_hour=100),
        window_mode="rolling",
        scope_mode="per_wallet",
        clock=Clock(),
    )

    manager.set_limits(GasLimits(per_hour=10), scope="small-wallet")
    assert not manager.can_spend(11, "small-wallet")
    assert manager.can_spend(100, "normal-wallet")
