"""Poll a feed, record every tick, run the detector, and vet alerts against the rules."""
from __future__ import annotations

import json
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path

from . import daily, intraday, store, wheel
from .config import Rules
from .models import PutQuote, Snapshot
from .rules import atm_iv, evaluate


def baselines(context: Snapshot, on=None) -> dict[str, intraday.Baseline]:
    """Normal daily volatility and beta per ticker, from closes before `on`."""
    on = on or context.date
    out = {}
    for t in context.tickers.values():
        hist = [(d, c) for d, c in t.daily if d < on]
        closes = [c for _, c in hist] or list(t.closes)
        sigma = daily.daily_sigma(closes)
        if sigma:
            market = [(d, c) for d, c in context.benchmark_daily if d < on]
            index = [c for _, c in market]
            out[t.ticker] = intraday.Baseline(
                sigma, daily.beta_of(hist, market), daily.daily_sigma(index),
                index[-1] if index else None)
    return out


def vet(context: Snapshot, rules: Rules, tick: intraday.Tick, put: intraday.Put,
        iv_rank: float | None = None, assigned_lots: int = 0):
    """Apply the entry rules to the alerted contract at the current price.

    Open interest, earnings date, account and history come from the context
    snapshot. Delta is not re-selected: the contract was picked before the drop.
    """
    t = context.tickers[tick.ticker]
    known = t.find_put(put.expiry, put.strike)
    quote = PutQuote(put.expiry, put.strike, put.bid, put.ask,
                     put.open_interest if put.open_interest is not None
                     else known.open_interest if known else None,
                     None, put.iv, put.delta)
    now = replace(t, price=tick.price, puts=(quote,))
    snap = replace(context, taken_at=tick.t,
                   benchmark_price=tick.market or context.benchmark_price)
    acct = rules.raw.get("paper_account")
    if acct:
        snap = replace(snap, portfolio_value=float(acct["portfolio_value"]),
                       cash=float(acct["cash"]))
    # At-the-money IV from the context snapshot: one out-of-the-money quote would overstate it.
    atm = atm_iv(t, context.date, rules.risk_free_rate)
    return evaluate(snap, now, quote, rules, iv_rank, atm, assigned_lots)


def verdict_text(e) -> str:
    blockers = [f"{c.rule} ({c.detail})" for c in e.checks
                if c.status == "fail" and c.rule != "delta"]
    if blockers:
        return "BLOCKED by " + "; ".join(blockers)
    unknown = [c.rule for c in e.checks if c.status == "na"]
    return "passes the entry rules" + (f"; unchecked: {', '.join(unknown)}" if unknown else "")


def tick_json(tick: intraday.Tick) -> str:
    puts = [{**asdict(p), "expiry": p.expiry.isoformat()} for p in tick.puts]
    return json.dumps({"t": tick.t.isoformat(), "ticker": tick.ticker, "price": tick.price,
                       "market": tick.market, "puts": puts})


def log_history(db: Path, rules: Rules):
    """Look up IV rank and assigned lots for a ticker in a paper log, if it exists."""
    def lookup(ticker: str):
        if not db.exists():
            return None, 0
        conn = store.connect(db)
        try:
            n, lo, hi = conn.execute(
                "SELECT COUNT(*), MIN(atm_iv), MAX(atm_iv) FROM iv_history WHERE ticker = ?",
                (ticker,)).fetchone()
            last = conn.execute(
                "SELECT atm_iv FROM iv_history WHERE ticker = ? ORDER BY day DESC LIMIT 1",
                (ticker,)).fetchone()
            rank = (100 * (last[0] - lo) / (hi - lo)
                    if n >= rules.iv_min_history_days and hi > lo else None)
            lots = len(wheel.held_lots(conn, ticker, "pass"))
            return rank, lots
        finally:
            conn.close()
    return lookup


def watch(poll, context: Snapshot, rules: Rules, cfg: dict, out_dir: Path,
          sleep, now, emit=print, history=lambda ticker: (None, 0)) -> None:
    """`poll()` returns the current ticks. Runs until the session closes.

    `history(ticker)` returns (IV rank or None, assigned lots) from the paper log.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    base, detectors = None, {}
    while now().time() <= intraday.SESSION_CLOSE:
        started = now()
        if started.time() >= intraday.SESSION_OPEN:
            base = base or baselines(context, started.date())
            try:
                ticks = poll()
            except Exception as err:          # a dropped poll must not end the day
                emit(f"{started:%H:%M} poll failed: {err}")
                ticks = []
            for tick in ticks:
                with (out_dir / f"{tick.t.date()}.jsonl").open("a") as f:
                    f.write(tick_json(tick) + "\n")
                if tick.ticker not in base:
                    continue
                d = detectors.setdefault(
                    tick.ticker, intraday.Detector(tick.ticker, base[tick.ticker], cfg))
                event = d.feed(tick)
                if not event:
                    continue
                line = intraday.describe(event)
                if event.kind == "fired":
                    line += "\n    " + verdict_text(
                        vet(context, rules, tick, event.put, *history(tick.ticker)))
                    line += "\n    Nothing was ordered. Check the news before acting."
                emit(line)
                with (out_dir / "alerts.log").open("a") as f:
                    f.write(line + "\n")
        spent = now() - started
        sleep(max(0.0, (timedelta(seconds=cfg["interval_seconds"]) - spent).total_seconds()))
