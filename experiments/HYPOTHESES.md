# Hypotheses, written before the experiment runs

Base = `strategies/assign_hold.toml` (accept assignment, 50% take-profit, no 200-day
filter, skip stocks 12% behind beta x SPY). Each variant changes one thing.

| id | variant | expectation |
|---|---|---|
| H1 | `trend_filter`: require price above 200-day average | fewer trades; helps in `knives`, costs in `reversion` |
| H2 | `dip`: bottom half of 52-week range and 3+ sessions off the low | helps in `reversion`, not in `premium` or `knives` |
| H3 | `managed_exits`: add defend, 2x stop and 21-day exit | smaller worst loss, lower average return |
| H4 | `hold_to_expiry`: no take-profit | more P&L per trade, fewer trades |
| H5 | `low_delta`: 0.10-0.20, return floor 8% | smaller losses, less P&L |
| H6 | `no_vol_filters`: drop IV rank, IV/realized and VIX rules | more trades; worse return where there is a premium |
| H7 | `no_knife_filter`: drop the relative-strength rule | worse in `knives`, little change elsewhere |
| H8 | `unlimited_lots`: keep selling while holding assigned shares | more exposure, worse worst case in `knives` |
| H9 | `down_day`: only sell after a 1-sigma drop today | fewer trades, slightly better entries in `reversion` |
| I1 | intraday: selling after the slowdown beats selling at the spike | true when the drop stops; false when it cascades |
| I2 | intraday: quiet days rarely raise alerts | under 5% of random days |
| N0 | `fair` world: no rule set has an edge | option P&L held to expiry is about minus costs |
