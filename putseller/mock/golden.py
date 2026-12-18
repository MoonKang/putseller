"""Write the golden dataset: the fixed, reviewable inputs every part reads."""
from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta
from pathlib import Path

from . import fundamentals, intraday, market

SEED = 7
DAYS = {
    "2026-03-16": "calm market before anything happens",
    "2026-04-24": "end of the market selloff",
    "2026-05-11": "early recovery",
    "2026-07-21": "DIPR has just finished its own dip",
    "2026-09-30": "KNIF after the first leg down",
    "2026-11-27": "KNIF after the second leg",
}
SPIKE_DAY = date(2026, 7, 21)
SPIKE_TICKER = "DIPR"
SCREEN_DAY = date(2026, 3, 16)


def spike_expiry(day: date = SPIKE_DAY) -> date:
    return market.fridays(day, 35, 45)[0]


def sessions(world: market.World) -> dict[str, list[dict]]:
    i = world.index(SPIKE_DAY)
    opening = world.close[SPIKE_TICKER][i - 1]
    return {sc.name: intraday.session(
        sc, SPIKE_TICKER, SPIKE_DAY, opening, round(world.vol[SPIKE_TICKER][i - 1], 4),
        spike_expiry(), beta=world.stock(SPIKE_TICKER).beta,
        market_open=world.close[market.BENCH][i - 1]) for sc in intraday.SCENARIOS}


def rules_text(source: str) -> str:
    """A rules file with the universe swapped for the mock tickers."""
    line = "universe = [" + ", ".join(f'"{t}"' for t in market.TICKERS) + "]"
    return "\n".join(line if row.startswith("universe = [") else row
                     for row in source.splitlines()) + "\n"


def files(root: Path) -> dict[str, str]:
    """File name -> contents for the whole dataset. `root` is the project folder."""
    world = market.generate(market.GOLDEN, SEED)
    out = {}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    names = [market.BENCH, *market.TICKERS]
    w.writerow(["date", *names, "VIX", *[f"{t}_atm_iv" for t in market.TICKERS]])
    for i, d in enumerate(world.days):
        w.writerow([d, *[world.close[n][i] for n in names], world.vix[i],
                    *[round(world.vol[t][i], 6) for t in market.TICKERS]])
    out["prices.csv"] = buf.getvalue()
    for day in DAYS:
        out[f"snapshots/{day}.json"] = json.dumps(
            world.snapshot(date.fromisoformat(day)), separators=(",", ":"))
    for name, ticks in sessions(world).items():
        out[f"intraday/{name}.jsonl"] = intraday.to_jsonl(ticks)
    at = world.index(SCREEN_DAY)
    prices = {t: world.close[t][at] for t in market.TICKERS}
    out["screen.json"] = json.dumps(fundamentals.scan_json(prices), indent=1)
    screen_cfg = (root / "screen.toml").read_text()
    head = screen_cfg.split("[criteria.moat_overrides]")[0]
    out["screen.toml"] = head + "[criteria.moat_overrides]\n" + "".join(
        f'{k} = "{v}"\n' for k, v in fundamentals.MOAT.items())
    out["rules.toml"] = rules_text((root / "strategies" / "assign_hold.toml").read_text())
    out["earnings.toml"] = "# Invented earnings dates, first one after the spike day\n" + "".join(
        f"{t} = {world.next_earnings(t, SPIKE_DAY)}\n" for t in market.TICKERS)
    out["README.md"] = readme()
    return out


def readme() -> str:
    lines = ["# Golden mock dataset", "",
             "**Everything here is invented.** Fictional tickers; `SPY` and `VIX` are synthetic",
             "series that only borrow the names. Regenerate with `python3 -m putseller mock`.",
             f"World `golden`, seed {SEED}. Option mids are Black-Scholes (r = {market.RATE:.0%}) of",
             "each quote's `iv`, to the cent.", "", "| ticker | role |", "|---|---|"]
    lines += [f"| {s.ticker} | {s.story} |" for s in market.STOCKS]
    lines += ["", "| scripted move | ticker | from | sessions | size |", "|---|---|---|---|---|"]
    lines += [f"| {s.label} | {s.ticker} | {s.start} | {s.sessions} | {s.total:+.0%} |"
              for s in market.GOLDEN_SHOCKS]
    lines += ["", "| snapshot | moment |", "|---|---|"]
    lines += [f"| {d} | {why} |" for d, why in DAYS.items()]
    lines += ["", "| intraday session | story | expected events |", "|---|---|---|"]
    lines += [f"| {s.name} | {s.story} | {', '.join(s.expect) or 'none'} |"
              for s in intraday.SCENARIOS]
    return "\n".join(lines) + "\n"


def write(root: Path, target: Path) -> int:
    made = files(root)
    for name, text in made.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return len(made)
