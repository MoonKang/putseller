"""Detect a fast drop that inflates put premium, then wait for it to slow.

Feed ticks in time order; each decision uses only ticks already seen. States:

  idle  -> armed   the drop over the window is abnormally large and put IV jumped
  armed -> fired   no new low for a while, IV off its peak but still elevated,
                   spread acceptable: alert
  armed -> dropped IV deflated before the fire conditions held, or timed out
  fired/dropped -> idle after a cooldown

Ticks are JSON lines:
  {"t": iso time, "ticker", "price", "market": SPY price,
   "puts": [{"expiry", "strike", "bid", "ask", "iv", "delta"}]}
"""
from __future__ import annotations

import json
import math
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

SESSION_OPEN, SESSION_CLOSE = time(9, 30), time(16, 0)   # US regular hours, exchange time
SESSION_MINUTES = 390


@dataclass(frozen=True)
class Put:
    expiry: date
    strike: float
    bid: float
    ask: float
    iv: float | None = None
    delta: float | None = None
    open_interest: int | None = None

    @property
    def key(self) -> tuple[date, float]:
        return self.expiry, self.strike

    @property
    def spread_pct(self) -> float | None:
        mid = (self.bid + self.ask) / 2
        return None if self.bid <= 0 or mid <= 0 else 100 * (self.ask - self.bid) / mid


@dataclass(frozen=True)
class Tick:
    t: datetime
    ticker: str
    price: float
    market: float | None
    puts: tuple[Put, ...]

    def find(self, key) -> Put | None:
        return next((p for p in self.puts if p.key == key), None)


def parse_tick(raw: dict) -> Tick:
    return Tick(
        datetime.fromisoformat(raw["t"]), raw["ticker"].upper(), float(raw["price"]),
        raw.get("market"),
        tuple(Put(date.fromisoformat(p["expiry"]), float(p["strike"]), float(p["bid"]),
                  float(p["ask"]), p.get("iv"), p.get("delta"), p.get("open_interest"))
              for p in raw.get("puts", [])))


def load_ticks(paths) -> list[Tick]:
    ticks = [parse_tick(json.loads(line))
             for path in paths for line in Path(path).read_text().splitlines() if line.strip()]
    return sorted(ticks, key=lambda x: (x.t, x.ticker))


def load_config(path) -> dict:
    return tomllib.loads(Path(path).read_text())


@dataclass(frozen=True)
class Baseline:
    """What is normal for this stock, from daily data before today."""
    daily_sigma: float          # standard deviation of daily log returns
    beta: float | None = None
    market_sigma: float | None = None        # same, for the index
    market_prev_close: float | None = None


@dataclass(frozen=True)
class Event:
    kind: str                   # armed | fired | dropped
    t: datetime
    ticker: str
    price: float
    put: Put
    base_put: Put               # same contract before the drop
    move_sigma: float           # size of the drop that armed the detector
    detail: str


@dataclass
class _Armed:
    since: datetime
    key: tuple
    base_put: Put
    move_sigma: float
    low: float
    low_at: datetime
    peak_iv: float


@dataclass
class Detector:
    ticker: str
    baseline: Baseline
    cfg: dict
    ticks: list[Tick] = field(default_factory=list)
    armed: _Armed | None = None
    quiet_until: datetime | None = None
    market_open: float | None = None         # first index price seen today
    day: date | None = None

    def _reset(self, now: datetime | None = None) -> None:
        self.armed = None
        if now is not None:
            self.quiet_until = now + timedelta(minutes=self.cfg["fire"]["cooldown_minutes"])

    def feed(self, tick: Tick) -> Event | None:
        session = self.cfg["session"]
        if not SESSION_OPEN <= tick.t.time() <= SESSION_CLOSE:
            return None
        if tick.t.date() != self.day:
            self.day, self.market_open = tick.t.date(), tick.market
        if self.ticks:
            gap = tick.t - self.ticks[-1].t
            if gap <= timedelta(0):
                return None                       # duplicate or out of order
            if tick.t.date() != self.ticks[-1].t.date() or \
                    gap > timedelta(minutes=session["max_gap_minutes"]):
                self.ticks, self.armed = [], None
        self.ticks.append(tick)
        window = timedelta(minutes=self.cfg["arm"]["window_minutes"])
        self.ticks = [x for x in self.ticks if x.t >= tick.t - window]

        opened = datetime.combine(tick.t.date(), SESSION_OPEN, tick.t.tzinfo)
        closed = datetime.combine(tick.t.date(), SESSION_CLOSE, tick.t.tzinfo)
        tradable = (opened + timedelta(minutes=session["skip_first_minutes"]) <= tick.t
                    <= closed - timedelta(minutes=session["skip_last_minutes"]))
        if self.armed:
            return self._watch(tick, tradable)
        if not tradable or (self.quiet_until and tick.t < self.quiet_until):
            return None
        return self._maybe_arm(tick, opened + timedelta(minutes=session["skip_first_minutes"]))

    def _maybe_arm(self, tick: Tick, earliest: datetime) -> Event | None:
        arm, want = self.cfg["arm"], self.cfg["contract"]
        # Compare with the highest price inside the window, using only ticks after the open.
        start = max((x for x in self.ticks if x.t >= earliest), key=lambda x: x.price)
        if start is tick:
            return None
        minutes = arm["window_minutes"]
        normal = self.baseline.daily_sigma * math.sqrt(minutes / SESSION_MINUTES)
        move = math.log(tick.price / start.price)
        if arm.get("require_stock_specific"):
            if not (tick.market and start.market and self.baseline.beta is not None):
                return None
            move -= self.baseline.beta * math.log(tick.market / start.market)
        sigmas = move / normal
        if sigmas > -arm["move_sigma"]:
            return None

        # The contract nearest the target delta *before* the drop, so strikes stay comparable.
        candidates = [
            p for p in start.puts
            if want["dte_min"] <= (p.expiry - tick.t.date()).days <= want["dte_max"]
            and p.delta is not None and p.iv is not None and tick.find(p.key) is not None
        ]
        if not candidates:
            return None
        base = min(candidates, key=lambda p: (abs(abs(p.delta) - want["target_delta"]), p.expiry))
        now = tick.find(base.key)
        if now.iv is None or now.iv - base.iv < arm["min_iv_jump"]:
            return None
        self.armed = _Armed(tick.t, base.key, base, sigmas, tick.price, tick.t, now.iv)
        return self._event("armed", tick, now,
                           f"{sigmas:.1f} sigma in {minutes} min, IV {base.iv:.0%} -> {now.iv:.0%}")

    def market_move(self, tick: Tick) -> float | None:
        """The index since yesterday's close (or today's first tick), in daily sigmas."""
        b = self.baseline
        start = b.market_prev_close or self.market_open
        if not (tick.market and start and b.market_sigma):
            return None
        return math.log(tick.market / start) / b.market_sigma

    def _watch(self, tick: Tick, tradable: bool) -> Event | None:
        a, fire = self.armed, self.cfg["fire"]
        put = tick.find(a.key)
        if tick.price < a.low:
            a.low, a.low_at = tick.price, tick.t
        timed_out = tick.t - a.since > timedelta(minutes=fire["timeout_minutes"])
        if put is None or put.iv is None:
            return self._drop(tick, a.base_put, "timed out without a quote") if timed_out else None
        a.peak_iv = max(a.peak_iv, put.iv)
        premium = put.iv - a.base_put.iv
        if premium < fire["min_iv_premium"]:
            return self._drop(tick, put, f"IV back to {put.iv:.0%}: premium gone")
        if timed_out:
            return self._drop(tick, put, "timed out")
        market = self.cfg.get("market", {})
        move = self.market_move(tick)
        falling = move is not None and move <= -market.get("falling_day_sigma", math.inf)
        policy = market.get("when_falling", "allow") if falling else "allow"
        wait = market["quiet_minutes_falling"] if policy == "wait_longer" else fire["quiet_minutes"]
        quiet = tick.t - a.low_at >= timedelta(minutes=wait)
        eased = a.peak_iv - put.iv >= fire["iv_off_peak"] - 1e-9
        spread = put.spread_pct
        if tradable and quiet and eased and spread is not None \
                and spread <= fire["max_spread_pct_of_mid"]:
            if policy == "skip":
                return self._drop(tick, put, f"whole market falling ({move:+.1f} sigma today)")
            where = "" if move is None else f", market {move:+.1f} sigma"
            event = self._event(
                "fired", tick, put,
                f"no new low for {wait} min{where}, IV {put.iv:.0%} "
                f"(peak {a.peak_iv:.0%}, before {a.base_put.iv:.0%}), spread {spread:.1f}%")
            self._reset(tick.t)
            return event
        return None

    def _event(self, kind: str, tick: Tick, put: Put, detail: str) -> Event:
        a = self.armed
        return Event(kind, tick.t, self.ticker, tick.price, put, a.base_put, a.move_sigma, detail)

    def _drop(self, tick: Tick, put: Put, why: str) -> Event:
        event = self._event("dropped", tick, put, why)
        self._reset(tick.t)
        return event


def describe(e: Event) -> str:
    return (f"{e.t:%Y-%m-%d %H:%M} {e.kind.upper():<7} {e.ticker} {e.price:.2f}  "
            f"{e.put.expiry} {e.put.strike:g}P {e.put.bid:.2f}/{e.put.ask:.2f} "
            f"(before {e.base_put.bid:.2f})  {e.detail}")


def replay(ticks: list[Tick], baselines: dict[str, Baseline], cfg: dict):
    """Run the detector over recorded ticks. Returns (events, outcomes, skipped tickers).

    Each outcome compares selling at the arm moment with selling at the fire
    moment (both at the bid), marked against the last ask seen that day.
    """
    detectors, events, skipped = {}, [], set()
    for tick in ticks:
        if tick.ticker not in baselines:
            skipped.add(tick.ticker)
            continue
        d = detectors.setdefault(tick.ticker, Detector(tick.ticker, baselines[tick.ticker], cfg))
        e = d.feed(tick)
        if e:
            events.append(e)
    outcomes, pending = [], {}

    def settle(armed: Event, result: Event | None) -> None:
        last = None
        for x in ticks:
            if x.ticker == armed.ticker and x.t.date() == armed.t.date() and x.find(armed.put.key):
                last = x.find(armed.put.key)
        fired = result is not None and result.kind == "fired"
        outcomes.append({
            "ticker": armed.ticker, "armed": armed.t,
            "result": result.kind if result else "unresolved",
            "sell_at_arm": armed.put.bid,
            "sell_at_fire": result.put.bid if fired else None,
            "close_ask": last.ask if last else None,
        })

    for e in events:
        if e.kind == "armed":
            if e.ticker in pending:         # the earlier one was lost to a gap or the close
                settle(pending.pop(e.ticker), None)
            pending[e.ticker] = e
        elif e.ticker in pending:
            settle(pending.pop(e.ticker), e)
    for armed in pending.values():
        settle(armed, None)
    outcomes.sort(key=lambda o: (o["armed"], o["ticker"]))
    return events, outcomes, sorted(skipped)


def format_replay(events, outcomes, skipped) -> str:
    out = [describe(e) for e in events] or ["no setups found"]
    if outcomes:
        out.append("\nEntry comparison (per share; P&L = bid sold - last ask that day)")
        out.append(f"  {'ticker':<7}{'armed':<18}{'arm bid':>8}{'arm P&L':>9}"
                   f"{'fire bid':>9}{'fire P&L':>10}")

        def f(v, spec=".2f"):
            return "-" if v is None else format(v, spec)

        for o in outcomes:
            pnl = lambda bid: None if bid is None or o["close_ask"] is None else bid - o["close_ask"]
            out.append(f"  {o['ticker']:<7}{o['armed']:%m-%d %H:%M}       {f(o['sell_at_arm']):>8}"
                       f"{f(pnl(o['sell_at_arm']), '+.2f'):>9}{f(o['sell_at_fire']):>9}"
                       f"{f(pnl(o['sell_at_fire']), '+.2f'):>10}")
    if skipped:
        out.append("skipped (no daily history in the context snapshot): " + ", ".join(skipped))
    return "\n".join(out)
