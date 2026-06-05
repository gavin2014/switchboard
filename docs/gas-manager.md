# Unified GasManager design

`GasManager` reconciles the two previous gas-accounting APIs:

- `GasBudgetTracker` used rolling hourly/daily windows and per-wallet ledgers.
- `GasTracker` used calendar-aligned hourly/daily resets and a global singleton.

The unified API is implemented in `switchboard/gas_manager.py` and exposes two independent configuration axes:

| Axis | Values | Use case |
| --- | --- | --- |
| `window_mode` | `rolling`, `calendar` | Rolling windows for per-wallet operational risk; calendar buckets for global daily/hourly budget resets. |
| `scope_mode` | `per_wallet`, `global` | Per-wallet accounting for agent wallets; global accounting for application-wide transaction throttling. |

Core methods:

- `can_spend(amount, scope=None) -> bool`
- `record(amount, scope=None) -> GasStatus`
- `status(scope=None) -> GasStatus`
- `set_limits(GasLimits(...), scope=None)`
- `resume(scope=None)` and `reset(scope=None)`

`GasBudgetTracker` and `GasTracker` are now compatibility wrappers around `GasManager`, preserving existing imports and method names while ensuring future behavior is implemented in one place.
