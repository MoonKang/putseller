"""Did the day-timing measures help in the past? A price-only check on daily history.

For each past day, compute the measures from data available that day, then see
where the stock was `horizon` sessions later relative to a strike set one
standard deviation below (scaled by that day's volatility, a rough stand-in for
a low-delta put). No option premiums are involved, so this measures assignment
risk and forward return, not profit.
"""
from __future__ import annotations

import math

from . import daily
from .daily import MARKET_DOWN
from .models import Snapshot

HORIZON = 26      # sessions, about 37 calendar days


def observations(snap: Snapshot, horizon: int = HORIZON) -> list[dict]:
    market = list(snap.benchmark_daily)
    rows = []
    for t in snap.tickers.values():
        hist = list(t.daily)
        for i in range(daily.MIN_YEAR, len(hist) - horizon):
            day, price = hist[i]
            past = hist[max(0, i - 300):i]
            mpast = [x for x in market if x[0] < day][-300:]
            mnow = dict(market).get(day)
            m = daily.compute(t.ticker, price, past, day, mnow, mpast)
            sigma = daily.daily_sigma([c for _, c in past])
            if m.score is None or not sigma:
                continue
            end = hist[i + horizon][1]
            strike = price * math.exp(-sigma * math.sqrt(horizon))
            rows.append({"metrics": m, "forward": end / price - 1, "below": end < strike})
    return rows


def report(rows: list[dict]) -> str:
    if not rows:
        return (f"Not enough history: each ticker needs more than {daily.MIN_YEAR + HORIZON} "
                "daily closes (fetch with a longer --years).")
    groups = [
        ("all days", lambda m: True),
        ("52w position under 25%", lambda m: m.position_52w < 0.25),
        ("52w position 25-75%", lambda m: 0.25 <= m.position_52w <= 0.75),
        ("52w position over 75%", lambda m: m.position_52w > 0.75),
        ("low (under 50%), 3+ sessions off low",
         lambda m: m.position_52w < 0.5 and m.sessions_since_low >= 3),
        ("low (under 50%), at or near new low",
         lambda m: m.position_52w < 0.5 and m.sessions_since_low < 3),
        *[(f"context: {c}", lambda m, c=c: m.context == c) for c in daily.CONTEXT_VALUE],
        ("sharp drop today, market also down",
         lambda m: m.day_move_sigma <= -1.5 and m.market_return_21d <= MARKET_DOWN),
        ("sharp drop today, market healthy",
         lambda m: m.day_move_sigma <= -1.5 and m.market_return_21d > MARKET_DOWN),
        ("day score 60+", lambda m: m.score >= 60),
        ("day score under 40", lambda m: m.score < 40),
    ]
    out = [f"{'group':<40}{'days':>7}{'avg fwd':>9}{'ended below strike':>20}"]
    for name, keep in groups:
        g = [r for r in rows if keep(r["metrics"])]
        if g:
            out.append(f"{name:<40}{len(g):>7}{sum(r['forward'] for r in g) / len(g):>9.1%}"
                       f"{sum(r['below'] for r in g) / len(g):>20.1%}")
        else:
            out.append(f"{name:<40}{0:>7}")
    out.append("Days overlap heavily, so the effective sample is far smaller than the count.")
    return "\n".join(out)
