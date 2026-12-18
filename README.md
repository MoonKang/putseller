# put-seller

Paper trading log for a rule-based put-selling strategy. It places no orders and
talks to no broker: it reads a snapshot file, applies the rules in `rules.toml`,
and records what would have been sold and how it turned out.

Standard library only (Python 3.11+), except the optional IBKR feed (`ib_async`).

## Usage

```bash
python3 -m putseller run data/snapshots/example.json
```

```bash
python3 -m putseller report
```

```bash
python3 -m unittest discover -s tests
```

### Day timing

```bash
python3 -m putseller day <snapshot>      # 52-week position and SPY-relative table
python3 -m putseller study <snapshot>    # how those measures fared on its history
```

Needs `daily` history per ticker and `market.benchmark` (see the snapshot format).

| measure | meaning |
|---|---|
| 52w pos | 0% at the 52-week closing low, 100% at the high |
| excess | 21-session return minus beta x SPY's return |
| today σ | today's move in units of 20-day daily volatility |
| since low | sessions since the lowest close of the last 63 (0 = today) |
| context | `market_selloff`, `company_specific`, `relative_strength` or `steady` |
| score | 0-100: cheapness 40, down day 20, off the low 20, context 20 |

Scores are logged on every run. Only keys present under `[day]` in a rules file
block trades. Weights can be changed with `[day.weights]`.

### Testing without a broker

```bash
python3 -m putseller mock                 # rewrite the golden dataset in data/mock/golden
python3 -m putseller day data/mock/golden/snapshots/2026-04-24.json
python3 -m putseller replay data/mock/golden/intraday/spike_then_base.jsonl --context data/mock/golden/snapshots/2026-07-21.json
python3 experiments/run.py report         # results in experiments/REPORT.md
```

All of it is synthetic; option mids are Black-Scholes prices. `putseller/backtest.py`
runs the paper engine day by day over a generated world. The broker tests need
`ib_async` and are skipped without it.

### Interactive Brokers feed and intraday alerts

Needs `pip install ib_async`, TWS or IB Gateway running with API access, and
market data subscriptions for stocks and options. Settings: `ibkr.toml`.
The connection is read-only and the code has no order calls.

```bash
python3 -m putseller fetch                                   # daily snapshot
python3 -m putseller run data/snapshots/<new file>.json
python3 -m putseller watch --context data/snapshots/<new file>.json
python3 -m putseller replay data/intraday/<date>.jsonl --context <snapshot>
```

Put next earnings dates in `data/earnings.toml`; the IBKR feed does not supply
them. `watch` polls about once a minute, records every quote to
`data/intraday/`, and prints alerts when the detector (`intraday.toml`) sees a
spike slow down. `replay` reruns it on recordings and compares selling at the
first spike with selling after it slows. **The feed has only been tested
against a stand-in, not a real TWS session.**

## The wheel

With a `[calls]` section, each assigned lot gets one covered call at a time: the
lowest strike at or above cost basis (put strike minus put premium) and not in
the money, 21-45 days out, if it pays at least `min_annualized_return_pct`.
Otherwise the shares are held and it tries again next run. A stock above the
strike at expiry is called away, freeing the cash for new puts. Snapshots need
`calls` quotes for held tickers.

| strategy file | what it adds |
|---|---|
| `wheel.toml` | tracked $500k paper cash, so sizing rules bind |
| `wheel_ladder.toml` | up to 3 puts per stock, each after a further 5% fall |
| `wheel_dynamic.toml` | ladder, plus at most one new put a day while SPY is falling |

`[regime] when_falling = "pause"` stops new puts instead. Intraday, `[market]`
in `intraday.toml` skips (default), delays or allows alerts while the index is
down two normal daily moves. Experiments: `experiments/wheel.py`; plain-language
summary: `SUMMARY.md`.

## Assignment

`rules.toml` accepts assignment: its only early exit is take-profit. A put that
finishes in the money is recorded as 100 shares at `strike - premium`, shown in
`report` and marked on later scans, and no new put opens on that ticker while
the lot is held. The older
strategy files keep their defend/stop/time exits for comparison;
`strategies/assign_hold.toml` and `strategies/dip.toml` use the new approach.

### Live data via the Robinhood Trading MCP

`.mcp.json` registers the Robinhood Trading MCP
(`https://agent.robinhood.com/mcp/trading`) for this project. In Claude Code,
run `/mcp`, select `robinhood-trading`, and authenticate. Then run `/scan`.

`/scan` (in `.claude/skills/scan/SKILL.md`) builds a snapshot from live data,
runs `putseller run` on it, and calls `review_option_order` to preview each
contract that passed. **It never places orders.** `.claude/settings.json`
blocks every MCP tool that places, cancels, or exercises. You place approved
trades yourself in the Robinhood app.

`run` does two things with one snapshot:

1. **Marks** every open paper position: applies the exit rules, and settles
   anything at or past expiry.
2. **Scans** every put in the snapshot and logs each contract inside the
   delta/expiry window with its verdict and the rules it failed.

The log lives in `data/paper.db` (SQLite, not committed). Snapshots in
`data/snapshots/` are committed: they are the chain archive, and any log can be
rebuilt by re-running them in order.

## What gets paper traded

One contract per position, sold at the bid and bought back at the ask.

- **pass**: the best contract (highest annualized return) per ticker that passed
  every rule. One running position per ticker.
- **near_miss**: a contract blocked by exactly one filter rule. One running
  position per ticker per blocking rule. These answer "what did this rule cost
  or save me?".

Each position records two outcomes: `exit_pnl` under the exit rules, and
`held_pnl` had it been held to expiry.

## Rules

`block_if_unknown` under `[entry]` lists rules where missing data blocks
instead (`rules.toml`: earnings).

`delta` and `dte` are selection rules: they choose which contracts on a chain are
candidates. Everything else is a filter. A rule whose data is missing from the
snapshot is recorded as `na` and does not block.

Every scan stores a hash and a copy of `rules.toml`, so each trade is tied to the
rules that produced it.

Portfolio rules (cash, concentration, collateral, stress) are checked against the
real account in the snapshot. Paper positions do not use up paper cash.

### Comparing strategies

Each file in `strategies/` is a complete rules file for one paper strategy.
Its `[paper_account]` section (`portfolio_value`, `cash`) replaces the real
account, so a strategy can be tested before the real account is funded. Give
each strategy its own log:

```bash
python3 -m putseller --db data/paper-moderate.db run <snapshot> --rules strategies/moderate.toml
```

```bash
python3 -m putseller --db data/paper-moderate.db report
```

`rules.toml` has no `[paper_account]`, so `/scan` proposes real trades only
from the real account.

### Choosing the universe (stock-quality screen)

Which stocks get scanned is decided separately and occasionally, not on every
scan. `/screen` saves a Robinhood scanner pull of the S&P 100 to
`data/screens/<date>.json`, then:

```bash
python3 -m putseller screen data/screens/<date>.json
```

checks each stock against `screen.toml` (size, profitability, debt, free cash
flow, valuation, beta, option liquidity, price; missing data fails; names under
`moat_overrides` may miss the margin floor), ranks the passing stocks by a
quality-and-value score, and fills up to `max_stocks` with at most `max_per_sector` per
sector and one share class per company. Current stocks that still pass keep
their place. It prints the proposal and changes nothing; `--apply` writes the
new `universe` line into `rules.toml` and every `strategies/*.toml`.

A dropped ticker with open paper positions is still marked until they settle
(`/scan` keeps fetching it), but no new positions open on it.

## Snapshot format

One JSON file per scan. `taken_at` must be in market local time and later than
the previous snapshot.

```json
{
  "taken_at": "2026-11-17T10:30:00-05:00",
  "account": {"portfolio_value": 100000, "cash": 60000},
  "holdings": [{"ticker": "MSFT", "sector": "Technology", "market_value": 9000}],
  "open_puts": [{"ticker": "KO", "strike": 60, "expiry": "2026-12-18",
                 "contracts": 1, "underlying_price": 62.1}],
  "tickers": [{
    "ticker": "KO", "sector": "Consumer Staples", "price": 62.10,
    "sma200": 60.40, "next_earnings": "2027-02-10", "iv_rank": null,
    "puts": [{"expiry": "2026-12-18", "strike": 60.0, "bid": 0.78, "ask": 0.82,
              "open_interest": 5100, "iv": null, "delta": null}]
  }]
}
```

Required: `taken_at`, `account`, and for each ticker `ticker`, `price`, and each
put's `expiry`, `strike`, `bid`, `ask`. Everything else is optional.

- `delta` / `iv` missing: computed from the mid price with Black-Scholes
  (European, no dividends, so approximate).
- `iv_rank` missing: computed from the at-the-money IV stored on each run, once
  `iv_rank.min_history_days` days exist.
- `closes` (per ticker, last 21 daily closes, oldest first) feeds the
  `iv_vs_realized` rule: at-the-money IV divided by 20-day realized volatility.
- `daily` (per ticker): `[["YYYY-MM-DD", close], ...]`, oldest first,
  split-adjusted. Rows dated on or after `taken_at` are ignored. `closes` and
  `sma200` are derived from it when absent.
- `market.benchmark`: `{"ticker": "SPY", "price": ..., "daily": [...]}`.
- `market.vix` and `market.vix_closes_1y` (about a year of daily closes) feed
  the `vix_level` and `vix_rank` rules. All three are set under `[timing]` in
  the rules file; deleting a key there disables that rule.
- A snapshot must keep including the tickers and contracts of open paper
  positions, or they cannot be marked. Missing ones are listed in the run output.

## Known simplifications

- Expiry settles at the price in the first snapshot on or after the expiry date.
- No commissions, fees or early assignment.
- Exit rules are checked only when a snapshot arrives, so a mid-day breach
  between snapshots is seen late.
