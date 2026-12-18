"""Day-level timing: where a stock sits in its 52-week range and against the market.

Uses completed daily closes dated before the snapshot, plus the snapshot price
as today's value, so nothing from the future can leak in. Closes must be
split-adjusted. Anything that cannot be computed is None, never guessed.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import date

from .models import Snapshot, TickerSnap

YEAR = 252
MIN_YEAR = 240          # sessions needed before a "52-week" figure is trusted
MIN_BETA = 120
LOW_LOOKBACK = 63       # "new low" means lowest close of about three months
SPLIT_JUMP = 0.45       # a bigger one-day move suggests unadjusted data

# 21-session moves that count as "falling", and how far behind beta x market
# a stock must be before the fall is treated as its own problem.
STOCK_DOWN = -0.05
MARKET_DOWN = -0.04
LAGGING = -0.05

DEFAULT_WEIGHTS = {"cheapness": 40, "down_day": 20, "stabilized": 20, "context": 20}
CONTEXT_VALUE = {"market_selloff": 1.0, "steady": 0.5, "relative_strength": 0.25,
                 "company_specific": 0.0}


@dataclass(frozen=True)
class DayMetrics:
    ticker: str
    position_52w: float | None = None      # 0 = at the low, 1 = at the high
    off_high_pct: float | None = None      # negative
    return_21d: float | None = None
    return_63d: float | None = None
    market_return_21d: float | None = None
    beta: float | None = None
    excess_21d: float | None = None        # return minus beta x market return
    excess_63d: float | None = None
    day_move_sigma: float | None = None    # today's move in units of daily volatility
    sessions_since_low: int | None = None  # 0 = today is the low
    context: str | None = None
    score: float | None = None             # 0-100, higher = better day to sell
    note: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _history(daily, today: date) -> list[tuple[date, float]]:
    return [(d, c) for d, c in daily if d < today]


def _suspect(closes: list[float]) -> bool:
    return any(a <= 0 or b <= 0 or abs(b / a - 1) > SPLIT_JUMP
               for a, b in zip(closes, closes[1:]))


def _ret(series: list[float], n: int) -> float | None:
    return None if len(series) <= n else series[-1] / series[-1 - n] - 1


def daily_sigma(closes: list[float], n: int = 20) -> float | None:
    """Standard deviation of the last n daily log returns (not annualized)."""
    closes = closes[-(n + 1):]
    if len(closes) < n + 1:
        return None
    r = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    mean = sum(r) / len(r)
    return math.sqrt(sum((x - mean) ** 2 for x in r) / (len(r) - 1))


def beta_of(stock: list[tuple[date, float]], market: list[tuple[date, float]]) -> float | None:
    """Slope of daily returns over the last year, using dates both series have."""
    m = dict(market)
    pairs = [(c, m[d]) for d, c in stock[-(YEAR + 1):] if d in m]
    if len(pairs) < MIN_BETA + 1:
        return None
    x = [b[1] / a[1] - 1 for a, b in zip(pairs, pairs[1:])]
    y = [b[0] / a[0] - 1 for a, b in zip(pairs, pairs[1:])]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    var = sum((v - mx) ** 2 for v in x)
    return None if var <= 0 else sum((a - mx) * (b - my) for a, b in zip(x, y)) / var


def classify(ret: float | None, market: float | None, excess: float | None) -> str | None:
    if ret is None or market is None or excess is None:
        return None
    if ret <= STOCK_DOWN:
        if excess <= LAGGING:
            return "company_specific"
        return "market_selloff" if market <= MARKET_DOWN else "steady"
    return "relative_strength" if market <= MARKET_DOWN else "steady"


def score_of(position: float | None, sigma_move: float | None, since_low: int | None,
             context: str | None, weights: dict | None = None) -> float | None:
    if None in (position, sigma_move, since_low, context):
        return None
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    parts = {
        "cheapness": 1 - position,
        "down_day": min(max(-sigma_move, 0) / 2, 1),    # full marks at a 2-sigma drop
        "stabilized": min(since_low / 5, 1),            # full marks after a week off the low
        "context": CONTEXT_VALUE[context],
    }
    total = sum(w.values())
    return None if total <= 0 else 100 * sum(w[k] * parts[k] for k in w) / total


def compute(ticker: str, price: float, daily, today: date, market_price: float | None = None,
            market_daily=(), weights: dict | None = None) -> DayMetrics:
    hist = _history(daily, today)
    if len(hist) < 21:
        return DayMetrics(ticker, note="not enough daily history")
    closes = [c for _, c in hist]
    series = closes + [price]
    if _suspect(series[-(YEAR + 1):]):
        return DayMetrics(ticker, note="one-day move over 45%: check for an unadjusted split")

    position = off_high = None
    if len(closes) >= MIN_YEAR:
        window = series[-(YEAR + 1):]
        lo, hi = min(window), max(window)
        if hi > lo:
            position = (price - lo) / (hi - lo)
        off_high = 100 * (price / hi - 1)

    sigma = daily_sigma(closes)
    move = None if not sigma else math.log(price / closes[-1]) / sigma

    since_low = None
    if len(series) >= LOW_LOOKBACK:
        recent = series[-LOW_LOOKBACK:]
        since_low = recent[::-1].index(min(recent))

    r21, r63 = _ret(series, 21), _ret(series, 63)
    m21 = beta = ex21 = ex63 = None
    mhist = _history(market_daily, today)
    if market_price and mhist:
        if mhist[-1][0] != hist[-1][0]:
            note = f"market history ends {mhist[-1][0]}, stock {hist[-1][0]}: not compared"
        else:
            note = ""
            mseries = [c for _, c in mhist] + [market_price]
            m21, m63 = _ret(mseries, 21), _ret(mseries, 63)
            beta = beta_of(hist, mhist)
            if beta is not None:
                if r21 is not None and m21 is not None:
                    ex21 = r21 - beta * m21
                if r63 is not None and m63 is not None:
                    ex63 = r63 - beta * m63
    else:
        note = "no market history"
    if position is None:
        note = note or "less than a year of history"
    context = classify(r21, m21, ex21)
    return DayMetrics(ticker, position, off_high, r21, r63, m21, beta, ex21, ex63, move,
                      since_low, context,
                      score_of(position, move, since_low, context, weights), note)


def for_ticker(snap: Snapshot, t: TickerSnap, weights: dict | None = None) -> DayMetrics:
    return compute(t.ticker, t.price, t.daily, snap.date, snap.benchmark_price,
                   snap.benchmark_daily, weights)


def table(metrics: list[DayMetrics]) -> str:
    def f(v, spec, scale=1.0):
        return "-" if v is None else format(v * scale, spec)

    out = [f"  {'ticker':<7}{'score':>6}{'52w pos':>8}{'off high':>9}{'21d':>7}{'SPY 21d':>8}"
           f"{'beta':>6}{'excess':>8}{'today σ':>8}{'since low':>10}  context"]
    for m in sorted(metrics, key=lambda m: -(m.score if m.score is not None else -1)):
        out.append(
            f"  {m.ticker:<7}{f(m.score, '.0f'):>6}{f(m.position_52w, '.0f', 100):>7}%"
            f"{f(m.off_high_pct, '.1f'):>8}%{f(m.return_21d, '+.1f', 100):>7}"
            f"{f(m.market_return_21d, '+.1f', 100):>8}{f(m.beta, '.2f'):>6}"
            f"{f(m.excess_21d, '+.1f', 100):>8}{f(m.day_move_sigma, '+.1f'):>8}"
            f"{'-' if m.sessions_since_low is None else m.sessions_since_low:>10}"
            f"  {m.context or '-'}" + (f"  ({m.note})" if m.note else ""))
    return "\n".join(out)
