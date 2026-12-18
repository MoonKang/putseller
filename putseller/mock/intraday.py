"""Synthetic one-minute sessions for the velocity detector.

A scenario is a piecewise-linear path for the stock (percent from the open) and
for the implied-vol shift (vol points). Puts are Black-Scholes prices of
base IV + shift. Noise is small and seeded.
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .. import bs
from .market import RATE, YEAR_DAYS, option_quote, strike_step

MINUTES = 391        # 9:30 to 16:00 inclusive


@dataclass(frozen=True)
class Scenario:
    name: str
    story: str
    price_path: tuple            # ((minute, pct move), ...)
    iv_path: tuple               # ((minute, vol points added), ...)
    expect: tuple                # event kinds the detector should raise, in order
    market_share: float = 0.0    # part of the stock's move the index explains (x beta)
    spread: float = 0.04
    gap: tuple = ()              # (first, last) minutes with no data


def _s(name, story, price, iv, expect, **kw):
    return Scenario(name, story, price, iv, expect, **kw)


CALM_IV = ((0, 0.0), (390, 0.0))
SCENARIOS = (
    _s("spike_then_base", "fast drop, then a base; IV eases but stays rich",
       ((0, 0), (120, 0), (132, -4.0), (150, -4.1), (240, -3.8), (390, -3.5)),
       ((0, 0), (120, 0), (132, .12), (150, .08), (240, .05), (390, .03)), ("armed", "fired")),
    _s("slower_lower", "the user's case: price keeps sliding slowly, put gets cheaper",
       ((0, 0), (120, 0), (132, -4.0), (140, -4.05), (390, -5.5)),
       ((0, 0), (120, 0), (132, .13), (150, .07), (390, .03)), ("armed", "fired")),
    _s("cascade", "drop, ten quiet minutes, then a second leg",
       ((0, 0), (120, 0), (132, -3.5), (146, -3.4), (160, -8.0), (390, -8.5)),
       ((0, 0), (120, 0), (132, .10), (146, .07), (160, .18), (390, .12)), ("armed", "fired")),
    _s("v_recovery", "drop fully reverses within minutes",
       ((0, 0), (120, 0), (130, -3.5), (134, -1.0), (140, 0), (390, 0)),
       ((0, 0), (120, 0), (130, .10), (134, .01), (140, 0), (390, 0)), ("armed", "dropped")),
    _s("slow_grind", "same total fall spread over the whole day",
       ((0, 0), (390, -4.5)), ((0, 0), (390, .06)), ()),
    _s("quiet", "nothing happens", ((0, 0), (390, 0.2)), CALM_IV, ()),
    _s("drop_without_iv", "price falls fast but options do not reprice",
       ((0, 0), (120, 0), (132, -4.0), (390, -4.0)), CALM_IV, ()),
    _s("open_noise", "spike in the first minutes after the open",
       ((0, 0), (10, -4.0), (390, -4.0)), ((0, 0), (10, .12), (60, .05), (390, .05)), ()),
    _s("late_spike", "spike too near the close: noticed, never acted on",
       ((0, 0), (370, 0), (382, -4.0), (390, -4.0)),
       ((0, 0), (370, 0), (382, .12), (390, .09)), ("armed",)),
    _s("wide_spread", "good setup but the market stays too wide",
       ((0, 0), (120, 0), (132, -4.0), (390, -3.8)),
       ((0, 0), (120, 0), (132, .12), (150, .08), (390, .06)), ("armed", "dropped"), spread=0.20),
    _s("data_gap", "feed drops out just after the spike",
       ((0, 0), (120, 0), (132, -4.0), (390, -3.8)),
       ((0, 0), (120, 0), (132, .12), (150, .08), (390, .05)), ("armed",), gap=(134, 160)),
    _s("market_wide", "the index falls with the stock: skipped while the market is falling",
       ((0, 0), (120, 0), (132, -4.0), (150, -4.1), (390, -3.6)),
       ((0, 0), (120, 0), (132, .12), (150, .08), (390, .04)), ("armed", "dropped"),
       market_share=1.0),
)


def _interp(path, minute: int) -> float:
    for (a, x), (b, y) in zip(path, path[1:]):
        if a <= minute <= b:
            return x if b == a else x + (y - x) * (minute - a) / (b - a)
    return path[-1][1]


def session(sc: Scenario, ticker: str, day: date, open_price: float, base_iv: float,
            expiry: date, beta: float = 1.0, market_open: float = 500.0, seed: int = 1,
            noise: float = 0.0003, iv_noise: float = 0.001, open_interest: int = 4000) -> list[dict]:
    """Tick dicts for one session. Strikes are fixed at the open, as `watch` does."""
    rng = random.Random(f"{sc.name}:{seed}")
    step = strike_step(open_price)
    dte = (expiry - day).days
    below = [k * step for k in range(int(open_price / step), int(open_price * 0.80 / step), -1)]
    n = 8
    strikes = below if len(below) <= n else [below[round(i * (len(below) - 1) / (n - 1))]
                                             for i in range(n)]
    start = datetime.fromisoformat(f"{day.isoformat()}T09:30:00-05:00")
    ticks = []
    for m in range(MINUTES):
        if sc.gap and sc.gap[0] <= m <= sc.gap[1]:
            continue
        move = _interp(sc.price_path, m) / 100
        price = round(open_price * (1 + move) * (1 + rng.gauss(0, noise)), 4)
        market = round(market_open * (1 + sc.market_share * move / beta)
                       * (1 + rng.gauss(0, noise / 3)), 4)
        shift = _interp(sc.iv_path, m) + rng.gauss(0, iv_noise)
        puts = []
        for k in strikes:
            iv = round(base_iv * (1 + 0.10 * max(min(
                -_log(k / price) / (dte / YEAR_DAYS) ** 0.5, 1.5), -0.3)) + shift, 6)
            q = option_quote(price, k, dte, max(iv, 0.05), sc.spread)
            puts.append({"expiry": expiry.isoformat(), "strike": k,
                         "open_interest": open_interest, **q})
        ticks.append({"t": (start + timedelta(minutes=m)).isoformat(), "ticker": ticker,
                      "price": price, "market": market, "puts": puts})
    return ticks


def _log(x):
    return math.log(x)


def to_jsonl(ticks: list[dict]) -> str:
    return "".join(json.dumps(t, separators=(",", ":")) + "\n" for t in ticks)
