"""Whole-portfolio mixes: index exposure, the wheel, index put selling and T-bills.

    python3 experiments/portfolio.py run      # about 20-30 minutes on 4 cores
    python3 experiments/portfolio.py report

Synthetic markets. Cash earns the same 4% used to price the options. No
dividends, taxes or commissions.
"""
from __future__ import annotations

import copy
import json
import math
import sys
from dataclasses import replace
from datetime import date, timedelta
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments"))

import wheel as wx                                       # noqa: E402
from putseller import backtest, bs                       # noqa: E402
from putseller.mock import market                        # noqa: E402

OUT = ROOT / "experiments" / "results"
SEEDS = range(300, 310)
LONG_END = date(2029, 12, 31)          # four years for the random markets
R = market.RATE
SLEEVE = 200_000                       # the part of a $500k account given to the wheel
TOTAL = 500_000


def sleeve_rules():
    """The wheel on $200k with wider caps, so most of that money is actually used."""
    rules = wx.variant("fewer_filters")
    raw = copy.deepcopy(rules.raw)
    raw["paper_account"] = {"portfolio_value": SLEEVE, "cash": SLEEVE, "track": True}
    raw["sizing"].update(max_pct_per_ticker=25, max_pct_per_sector=40, max_pct_collateral=100)
    raw["risk"]["max_stress_loss_pct"] = 25
    raw["entry"]["min_annualized_return_pct"] = 10
    return replace(rules, raw=raw, version="sleeve")


def accrue(days, cash_by_day):
    """Interest earned to date on a daily cash balance."""
    total, out = 0.0, [0.0]
    for i in range(1, len(days)):
        total += (cash_by_day[i - 1] + total) * R * (days[i] - days[i - 1]).days / 365
        out.append(total)
    return out


def wheel_curve(world, end):
    """Sleeve value per day, as growth of 1, with interest on the cash not in shares."""
    conn, last = backtest.run(world, sleeve_rules(), end=end)
    days = world.sim_days(end=last)
    equity = dict(conn.execute("SELECT day, value FROM equity"))
    invested = dict(conn.execute("SELECT day, invested FROM equity"))
    lots = conn.execute(
        "SELECT a.ticker, a.assigned_date, e.exit_date FROM assignments a JOIN positions p"
        " ON p.id = a.position_id LEFT JOIN lot_exits e ON e.position_id = a.position_id"
        " WHERE p.kind = 'pass'").fetchall()
    cash = []
    for d in days:
        iso = d.isoformat()
        shares = sum(100 * world.close[t][world.index(d)] for t, a, x in lots
                     if a <= iso and (x is None or iso < x))
        cash.append(equity[iso] - shares)          # put collateral stays in T-bills
    interest = accrue(days, cash)
    plain = [equity[d.isoformat()] / SLEEVE for d in days]
    full = [(equity[d.isoformat()] + i) / SLEEVE for d, i in zip(days, interest)]
    use = sum(invested[d.isoformat()] / equity[d.isoformat()] for d in days) / len(days)
    conn.close()
    return days, plain, full, use


def index_curve(world, days):
    first = world.close["SPY"][world.index(days[0])]
    return [world.close["SPY"][world.index(d)] / first for d in days]


def bills_curve(days):
    return [math.exp(R * (d - days[0]).days / 365) for d in days]


def trend_curve(world, days):
    """Hold the index only while it is above its 200-day average, checked monthly."""
    value, out, holding = 1.0, [1.0], None
    for prev, d in zip(days, days[1:]):
        i = world.index(prev)
        if holding is None or d.month != prev.month:
            holding = world.close["SPY"][i] > sum(world.close["SPY"][i - 199:i + 1]) / 200
        if holding:
            value *= world.close["SPY"][world.index(d)] / world.close["SPY"][i]
        else:
            value *= math.exp(R * (d - prev).days / 365)
        out.append(value)
    return out


def index_putwrite_curve(world, days, moneyness=0.98, dte=35, cost=0.01):
    """Sell a cash-secured index put 2% below the market, hold to expiry, repeat."""
    def iv(i, price, strike, t):
        atm = world.vix[i] / 100
        m = -math.log(strike / price) / math.sqrt(t)
        return atm * (1 + world.spec.skew * max(min(m, 1.5), -0.3))

    cash, units, strike, expiry, out = 1.0, 0.0, 0.0, None, []
    prev = days[0]
    for d in days:
        cash *= math.exp(R * (d - prev).days / 365)
        prev = d
        i = world.index(d)
        price = world.close["SPY"][i]
        if expiry and d >= expiry:
            cash -= units * max(strike - price, 0)
            expiry = None
        if expiry is None:
            strike, expiry = price * moneyness, d + timedelta(days=dte)
            while expiry.weekday() >= 5:
                expiry += timedelta(days=1)
            t = (expiry - d).days / 365
            units = cash / strike                       # fully cash secured
            cash += units * bs.put_price(price, strike, t, R, iv(i, price, strike, t)) * (1 - cost)
        t = max((expiry - d).days, 0) / 365
        owed = units * (bs.put_price(price, strike, t, R, iv(i, price, strike, t)) if t else 0)
        out.append(cash - owed)
    return [v / out[0] for v in out]


# name -> weights of the components (each rebalanced never: buy the mix and hold)
MIXES = {
    "index only": {"index": 1.0},
    "T-bills only": {"bills": 1.0},
    "wheel, idle cash 0%": {"wheel_plain": 0.4, "zero": 0.6},
    "wheel + T-bills": {"wheel": 0.4, "bills": 0.6},
    "index put selling": {"putwrite": 1.0},
    "50 index + 40 wheel + 10 bills": {"index": 0.5, "wheel": 0.4, "bills": 0.1},
    "50 trend index + 40 wheel + 10": {"trend": 0.5, "wheel": 0.4, "bills": 0.1},
    "40 index + 40 put sell + 20 bills": {"index": 0.4, "putwrite": 0.4, "bills": 0.2},
    "60 index + 40 T-bills": {"index": 0.6, "bills": 0.4},
}


def one(job):
    kind, seed = job
    spec = wx.SCENARIOS.get(kind) or market.WORLDS[kind]
    end = date(2026, 12, 31) if kind in wx.SCENARIOS else LONG_END
    world = market.generate(spec, seed, end=end + timedelta(days=90))
    days, plain, full, use = wheel_curve(world, end)
    parts = {"index": index_curve(world, days), "bills": bills_curve(days),
             "zero": [1.0] * len(days), "wheel": full, "wheel_plain": plain,
             "trend": trend_curve(world, days), "putwrite": index_putwrite_curve(world, days)}
    years = (days[-1] - days[0]).days / 365
    res = {"kind": kind, "seed": seed, "years": years, "use": use, "mixes": {}}
    for name, weights in MIXES.items():
        curve = [sum(w * parts[p][i] for p, w in weights.items()) for i in range(len(days))]
        res["mixes"][name] = {"ret": 100 * (curve[-1] ** (1 / years) - 1),
                              "dd": backtest.drawdown_pct(curve)}
    return res


def experiment():
    jobs = [(k, s) for k in (*wx.SCENARIOS, *wx.RANDOM) for s in SEEDS]
    with Pool() as pool, (OUT / "portfolio.jsonl").open("w") as f:
        for i, res in enumerate(pool.imap_unordered(one, jobs), 1):
            f.write(json.dumps(res) + "\n")
            f.flush()
            if i % 20 == 0:
                print(f"{i}/{len(jobs)}", flush=True)


def report():
    rows = [json.loads(x) for x in (OUT / "portfolio.jsonl").open()]
    out = ["Each cell: return per year / worst fall, average of 10 seeds."]
    kinds = (*wx.SCENARIOS, *wx.RANDOM)
    for kind in kinds:
        g = [r for r in rows if r["kind"] == kind]
        out.append(f"\n== {kind} ({g[0]['years']:.0f} year(s); wheel sleeve in use "
                   f"{100 * wx.mean([r['use'] for r in g]):.0f}%)")
        for name in MIXES:
            ret = [r["mixes"][name]["ret"] for r in g]
            dd = [r["mixes"][name]["dd"] for r in g]
            out.append(f"   {name:<36}{wx.mean(ret):>7.1f}% /{wx.mean(dd):>7.1f}%"
                       f"    worst seed {min(ret):>6.1f}%")
    out.append("\n== across the four random markets (equal weight)")
    g = [r for r in rows if r["kind"] in wx.RANDOM]
    for name in MIXES:
        ret = wx.mean([r["mixes"][name]["ret"] for r in g])
        dd = wx.mean([r["mixes"][name]["dd"] for r in g])
        out.append(f"   {name:<36}{ret:>7.1f}% /{dd:>7.1f}%")
    text = "\n".join(out)
    (OUT / "portfolio.txt").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    {"run": experiment, "report": report}[sys.argv[1] if len(sys.argv) > 1 else "report"]()
