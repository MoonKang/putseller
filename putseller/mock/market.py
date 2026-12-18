"""Synthetic daily market: prices, volatility, option chains and earnings dates.

Option mids are Black-Scholes prices (putseller.bs) of a stated implied
volatility, rounded to the cent, with a symmetric bid/ask around them.
Tickers are fictional. Weekends are skipped; there are no holidays or dividends.

A world is fully determined by (WorldSpec, seed).
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from .. import bs
from ..models import parse_snapshot

RATE = 0.04
YEAR_DAYS = 365
HISTORY_START = date(2024, 1, 1)
SIM_START = date(2026, 1, 5)
SIM_END = date(2027, 12, 31)
DAILY_ROWS = 300            # daily closes carried in each snapshot
BENCH = "SPY"               # a synthetic index proxy, unrelated to real SPY prices


@dataclass(frozen=True)
class Stock:
    ticker: str
    sector: str
    price: float            # on HISTORY_START
    beta: float
    idio_vol: float         # annualized, on top of the market part
    drift: float            # annual, in excess of the world's base drift
    open_interest: int      # typical for a near-the-money strike
    spread: float           # bid/ask width as a fraction of mid
    story: str


STOCKS = (
    Stock("STDY", "Consumer Defensive", 62, 0.55, 0.12, 0.02, 4000, 0.035, "steady compounder"),
    Stock("DIPR", "Technology", 150, 1.15, 0.22, 0.05, 6000, 0.035, "quality name that dips and recovers"),
    Stock("KNIF", "Industrials", 95, 1.00, 0.24, -0.02, 2500, 0.045, "company-specific collapse"),
    Stock("CYCL", "Energy", 110, 1.30, 0.30, 0.00, 3500, 0.040, "volatile cyclical"),
    Stock("SHLD", "Healthcare", 180, 0.45, 0.13, 0.04, 3000, 0.035, "holds up in selloffs"),
    Stock("BNKA", "Financial Services", 120, 1.10, 0.18, 0.01, 5000, 0.035, "bank"),
    Stock("CLUB", "Consumer Cyclical", 210, 0.80, 0.15, 0.04, 2800, 0.040, "thin-margin wide-moat retailer"),
    Stock("THIN", "Utilities", 48, 0.50, 0.14, 0.00, 180, 0.180, "illiquid options"),
)
TICKERS = tuple(s.ticker for s in STOCKS)


@dataclass(frozen=True)
class Shock:
    """A scripted move: `total` simple return spread evenly over `sessions`."""
    ticker: str             # BENCH moves every stock through its beta
    start: date
    sessions: int
    total: float
    label: str


GOLDEN_SHOCKS = (
    Shock(BENCH, date(2026, 4, 6), 15, -0.13, "market selloff"),
    Shock(BENCH, date(2026, 5, 4), 40, 0.12, "market recovery"),
    Shock("DIPR", date(2026, 7, 6), 12, -0.18, "own dip"),
    Shock("DIPR", date(2026, 8, 3), 45, 0.20, "own recovery"),
    Shock("KNIF", date(2026, 9, 7), 20, -0.30, "collapse, first leg"),
    Shock("KNIF", date(2026, 11, 2), 20, -0.22, "collapse, second leg"),
    Shock(BENCH, date(2027, 3, 1), 10, -0.09, "second selloff"),
)


@dataclass(frozen=True)
class WorldSpec:
    """The assumptions a world is built on. Backtest results only reflect these."""
    name: str = "golden"
    vrp: float = 1.15               # implied / expected volatility (1 = options fairly priced)
    skew: float = 0.10              # extra IV per unit of -ln(K/S)/sqrt(T)
    drift: float = 0.07             # annual drift of the market
    constant_vol: bool = False      # True: no clustering, no stress regime
    stress_start: float = 0.006     # daily chance of entering a stress regime
    stress_end: float = 0.07        # daily chance of leaving it
    reversion: float = 0.0          # pull of idiosyncratic price toward its recent mean, per day
    knife: float = 0.0              # daily chance per stock of a persistent company-specific slide
    earnings_jump: float = 2.5      # earnings-day move, in units of a normal day
    shocks: tuple[Shock, ...] = ()
    noise_in_shocks: float = 0.25   # noise kept while a scripted shock runs


GOLDEN = WorldSpec(shocks=GOLDEN_SHOCKS, stress_start=0.0)
FAIR = WorldSpec("fair", vrp=1.0, skew=0.0, drift=RATE, constant_vol=True,
                 stress_start=0.0, earnings_jump=0.0)
PREMIUM = WorldSpec("premium")
REVERSION = WorldSpec("reversion", reversion=0.03)
KNIVES = WorldSpec("knives", knife=0.004)
WORLDS = {w.name: w for w in (GOLDEN, FAIR, PREMIUM, REVERSION, KNIVES)}


def weekdays(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def fridays(after: date, dte_min: int, dte_max: int) -> list[date]:
    d = after + timedelta(days=dte_min)
    d += timedelta(days=(4 - d.weekday()) % 7)
    out = []
    while (d - after).days <= dte_max:
        out.append(d)
        d += timedelta(days=7)
    return out


def strike_step(price: float) -> float:
    return 0.5 if price < 25 else 1.0 if price < 75 else 2.5 if price < 150 else 5.0


def option_quote(price: float, strike: float, dte: int, iv: float, spread: float,
                 right: str = "P") -> dict:
    """Black-Scholes mid to the cent, with a symmetric market around it.

    Nearly worthless puts are quoted 0.00 bid, like a real chain, so that open
    positions can still be marked and bought back.
    """
    t = dte / YEAR_DAYS
    value, greek = ((bs.put_price, bs.put_delta) if right == "P"
                    else (bs.call_price, bs.call_delta))
    mid = round(value(price, strike, t, RATE, iv), 2)
    half = max(0.01, round(mid * spread / 2, 2))
    bid, ask = round(mid - half, 2), round(mid + half, 2)
    if bid <= 0:
        bid, ask = 0.0, max(0.01, round(2 * mid, 2))
    return {"bid": bid, "ask": ask, "iv": iv,
            "delta": round(greek(price, strike, t, RATE, iv), 6)}


@dataclass
class World:
    spec: WorldSpec
    seed: int
    days: list[date]
    close: dict[str, list[float]]       # includes BENCH
    vol: dict[str, list[float]]         # annualized ATM implied vol per ticker per day
    vix: list[float]
    earnings: dict[str, list[date]]
    stocks: tuple[Stock, ...] = STOCKS
    _index: dict = field(default_factory=dict)

    def index(self, day: date) -> int:
        if not self._index:
            self._index = {d: i for i, d in enumerate(self.days)}
        return self._index[day]

    def sim_days(self, start: date = SIM_START, end: date = SIM_END) -> list[date]:
        return [d for d in self.days if start <= d <= end]

    def stock(self, ticker: str) -> Stock:
        return next(s for s in self.stocks if s.ticker == ticker)

    def next_earnings(self, ticker: str, day: date) -> date | None:
        return next((e for e in self.earnings[ticker] if e >= day), None)

    def iv(self, ticker: str, day: date, strike: float, expiry: date) -> float:
        i = self.index(day)
        price = self.close[ticker][i]
        t = max((expiry - day).days, 1) / YEAR_DAYS
        atm = self.vol[ticker][i]
        nxt = self.next_earnings(ticker, day)
        if nxt and nxt <= expiry and self.spec.earnings_jump:
            jump = self.spec.earnings_jump * atm / math.sqrt(252)
            atm = math.sqrt(atm * atm + jump * jump / t)
        moneyness = -math.log(strike / price) / math.sqrt(t)
        factor = 1 + self.spec.skew * max(min(moneyness, 1.5), -0.3)
        return round(atm * factor, 6)

    def call(self, ticker: str, day: date, expiry: date, strike: float) -> dict | None:
        return self.put(ticker, day, expiry, strike, "C")

    def calls(self, ticker: str, day: date, floor: float, dte=(21, 45), extra=()) -> list[dict]:
        """Calls from around `floor` (or the price, if higher) up to 12% above it."""
        price = self.close[ticker][self.index(day)]
        step = strike_step(price)
        lo = math.floor(min(floor, price) / step)
        hi = math.ceil(max(floor, price) * 1.12 / step)
        wanted = {(e, k * step) for e in fridays(day, *dte) for k in range(lo, hi + 1)}
        wanted |= {(e, k) for e, k in extra if e > day}
        return [self.call(ticker, day, e, k) for e, k in sorted(wanted)]

    def put(self, ticker: str, day: date, expiry: date, strike: float,
            right: str = "P") -> dict | None:
        s = self.stock(ticker)
        price = self.close[ticker][self.index(day)]
        dte = (expiry - day).days
        if dte <= 0:
            return None
        q = option_quote(price, strike, dte, self.iv(ticker, day, strike, expiry), s.spread, right)
        distance = abs(math.log(strike / price))
        oi = int(s.open_interest * math.exp(-6 * distance))
        return {"expiry": expiry.isoformat(), "strike": strike, "open_interest": oi, **q}

    def chain(self, ticker: str, day: date, dte=(21, 60), strikes=(0.70, 1.0),
              extra=()) -> list[dict]:
        price = self.close[ticker][self.index(day)]
        step = strike_step(price)
        lo = math.ceil(price * strikes[0] / step)
        hi = math.floor(price * strikes[1] / step) + 1          # first strike above the price
        wanted = {(e, k * step) for e in fridays(day, *dte) for k in range(lo, hi + 1)}
        wanted |= {(e, k) for e, k in extra if e > day}
        return [self.put(ticker, day, e, k) for e, k in sorted(wanted)]

    def snapshot(self, day: date, dte=(21, 60), strikes=(0.70, 1.0), contracts=(),
                 tickers=None, account=(500_000, 500_000), daily_rows=DAILY_ROWS,
                 lots=None, call_contracts=()) -> dict:
        """A snapshot dict in the README format, taken at the close of `day`.

        `contracts` are (ticker, expiry, strike) that must be present for marking.
        `lots` (ticker -> cost basis) adds a call chain for held shares, and
        `call_contracts` the open calls. `daily` holds only sessions before `day`.
        """
        i = self.index(day)
        lo = max(0, i - daily_rows)

        def rows(name):
            return [[self.days[j].isoformat(), self.close[name][j]] for j in range(lo, i)]

        out = []
        for ticker in tickers or [s.ticker for s in self.stocks]:
            extra = [(e, k) for t, e, k in contracts if t == ticker]
            nxt = self.next_earnings(ticker, day)
            out.append({
                "ticker": ticker, "sector": self.stock(ticker).sector,
                "price": self.close[ticker][i], "iv_rank": None,
                "next_earnings": nxt.isoformat() if nxt else None,
                "closes": self.close[ticker][max(0, i - 20):i + 1],
                "daily": rows(ticker),
                "puts": self.chain(ticker, day, dte, strikes, extra),
                "calls": self.calls(ticker, day, lots[ticker], extra=[
                    (e, k) for t, e, k in call_contracts if t == ticker])
                if lots and ticker in lots else [],
            })
        return {
            "taken_at": f"{day.isoformat()}T16:00:00-05:00", "source": f"mock:{self.spec.name}",
            "account": {"portfolio_value": account[0], "cash": account[1]},
            "holdings": [], "open_puts": [],
            "market": {"vix": self.vix[i], "vix_closes_1y": self.vix[max(0, i - 251):i + 1],
                       "benchmark": {"ticker": BENCH, "price": self.close[BENCH][i],
                                     "daily": rows(BENCH)}},
            "tickers": out,
        }

    def parsed(self, day: date, **kw):
        return parse_snapshot(self.snapshot(day, **kw))


def generate(spec: WorldSpec = GOLDEN, seed: int = 7, stocks: tuple[Stock, ...] = STOCKS,
             end: date = SIM_END + timedelta(days=90)) -> World:
    rng = random.Random(f"{spec.name}:{seed}")
    days = weekdays(HISTORY_START, end)
    n = len(days)
    market_vol = 0.15

    shock_moves: dict[str, dict[int, float]] = {}
    for sh in spec.shocks:
        first = next(i for i, d in enumerate(days) if d >= sh.start)
        per = math.log(1 + sh.total) / sh.sessions
        for j in range(first, min(first + sh.sessions, n)):
            moves = shock_moves.setdefault(sh.ticker, {})
            moves[j] = moves.get(j, 0.0) + per

    earnings = {}
    for k, s in enumerate(stocks):
        first = 20 + 7 * k
        earnings[s.ticker] = [days[i] for i in range(first, n, 63)]

    close = {BENCH: [500.0], **{s.ticker: [float(s.price)] for s in stocks}}
    vol = {s.ticker: [] for s in stocks}
    vix: list[float] = []
    # Exponentially weighted variance of each driver: what "the option market" expects.
    ewma_m = market_vol ** 2
    ewma_i = {s.ticker: s.idio_vol ** 2 for s in stocks}
    idio_log = {s.ticker: [0.0] for s in stocks}
    sliding = {s.ticker: 0 for s in stocks}
    stress = False

    def implied(s: Stock) -> float:
        if spec.constant_vol:
            return math.sqrt((s.beta * market_vol) ** 2 + s.idio_vol ** 2)
        var_m = 0.7 * ewma_m + 0.3 * market_vol ** 2
        var_i = 0.7 * ewma_i[s.ticker] + 0.3 * s.idio_vol ** 2
        return spec.vrp * math.sqrt(s.beta ** 2 * var_m + var_i)

    def record_day():
        for s in stocks:
            vol[s.ticker].append(implied(s))
        m = market_vol ** 2 if spec.constant_vol else 0.7 * ewma_m + 0.3 * market_vol ** 2
        noise = 0 if spec.constant_vol else rng.gauss(0, 0.4)
        vix.append(round(max(9.0, 100 * spec.vrp * math.sqrt(m) + noise), 2))

    record_day()
    for i in range(1, n):
        dt = (days[i] - days[i - 1]).days / YEAR_DAYS
        if not spec.constant_vol:
            stress = (rng.random() > spec.stress_end) if stress else rng.random() < spec.stress_start
        sig_m = market_vol * (2.2 if stress else 1.0)
        scripted_m = shock_moves.get(BENCH, {}).get(i)
        damp_m = spec.noise_in_shocks if scripted_m is not None else 1.0
        mu_m = spec.drift - (0.60 if stress else 0.0)
        shock_m = sig_m * math.sqrt(dt) * rng.gauss(0, 1) * damp_m
        r_m = (mu_m - 0.5 * sig_m ** 2) * dt + shock_m
        if scripted_m is not None:
            r_m = scripted_m + shock_m
        close[BENCH].append(round(close[BENCH][-1] * math.exp(r_m), 4))

        for s in stocks:
            t = s.ticker
            sig_i = s.idio_vol * (1.4 if stress else 1.0)
            scripted_i = shock_moves.get(t, {}).get(i)
            quiet = spec.noise_in_shocks if (scripted_i is not None or scripted_m is not None) else 1.0
            z = rng.gauss(0, 1)
            noise = sig_i * math.sqrt(dt) * z * quiet
            if days[i] in earnings[t] and spec.earnings_jump:
                total = math.sqrt(s.beta ** 2 * market_vol ** 2 + s.idio_vol ** 2)
                noise += spec.earnings_jump * total / math.sqrt(252) * rng.gauss(0, 1) * quiet
            extra = 0.0
            if spec.reversion:
                recent = idio_log[t][-60:]
                extra -= spec.reversion * (idio_log[t][-1] - sum(recent) / len(recent))
            if spec.knife:
                if sliding[t] == 0 and rng.random() < spec.knife:
                    sliding[t] = 30
                    extra -= 0.07                       # the first bad day
                elif sliding[t]:
                    sliding[t] -= 1
                    extra -= 0.008                      # and it keeps going
            idio = (s.drift - 0.5 * s.idio_vol ** 2) * dt + noise + extra
            if spec.constant_vol:
                # Exactly lognormal with the priced volatility and risk-free drift.
                total = implied(s)
                rho = s.beta * market_vol / total
                z_m = shock_m / (sig_m * math.sqrt(dt))
                ret = (RATE - 0.5 * total ** 2) * dt + total * math.sqrt(dt) * (
                    rho * z_m + math.sqrt(1 - rho * rho) * z)
                idio = ret - s.beta * r_m
            else:
                systematic = s.beta * r_m
                ret = systematic + idio
                if scripted_i is not None:
                    ret = systematic + scripted_i + noise
                    idio = scripted_i + noise
            idio_log[t].append(idio_log[t][-1] + idio)
            close[t].append(round(close[t][-1] * math.exp(ret), 4))
            ewma_i[t] = 0.94 * ewma_i[t] + 0.06 * (idio * idio / dt if days[i] not in earnings[t]
                                                   else ewma_i[t])
        ewma_m = 0.94 * ewma_m + 0.06 * r_m * r_m / dt
        record_day()

    return World(spec, seed, days, close, vol, vix, earnings, stocks)
