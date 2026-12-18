"""Wheel, ladder and market-brake experiments on a tracked $500k paper account.

    python3 experiments/wheel.py run       # about 1 hour on 4 cores; resumes if stopped
    python3 experiments/wheel.py intraday  # should a market-wide drop be skipped?
    python3 experiments/wheel.py report
"""
from __future__ import annotations

import copy
import json
import math
import sys
from dataclasses import asdict, replace
from datetime import date
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments"))

import run as earlier                                    # noqa: E402  (intraday session maker)
from putseller import backtest, intraday, study          # noqa: E402
from putseller.config import load_rules                  # noqa: E402
from putseller.mock import intraday as mi, market        # noqa: E402
from putseller.models import parse_snapshot              # noqa: E402

OUT = ROOT / "experiments" / "results"
SEEDS = range(200, 210)


def _scene(name, *shocks, drift=0.07):
    return replace(market.PREMIUM, name=name, drift=drift, stress_start=0.0,
                   shocks=tuple(market.Shock(t, date.fromisoformat(d), n, x, name)
                                for t, d, n, x in shocks))


# Scripted one-year situations (options 15% rich, as in the `premium` world).
SCENARIOS = {
    "rising": _scene("rising", drift=0.18),
    "sideways": _scene("sideways", drift=0.0),
    "crash_rebound": _scene("crash_rebound", ("SPY", "2026-03-02", 20, -0.20),
                            ("SPY", "2026-04-01", 45, 0.22)),
    "crash_stays": _scene("crash_stays", ("SPY", "2026-03-02", 20, -0.20), drift=0.0),
    "slow_bear": _scene("slow_bear", ("SPY", "2026-01-12", 240, -0.28), drift=0.0),
    "one_collapses": _scene("one_collapses", ("KNIF", "2026-03-02", 60, -0.45)),
    "one_dips_back": _scene("one_dips_back", ("DIPR", "2026-03-02", 15, -0.22),
                            ("DIPR", "2026-03-25", 50, 0.28)),
}
FOCUS = {"one_collapses": "KNIF", "one_dips_back": "DIPR"}
RANDOM = ("fair", "premium", "reversion", "knives")
PAUSE = {"fall_5d_pct": 4, "fall_day_sigma": 2.0, "when_falling": "pause"}

# name -> (strategy file, {section: changes or None to drop the section}, tracked account)
VARIANTS = {
    "puts_only": ("wheel", {"calls": None}, True),
    "wheel": ("wheel", {}, True),
    "calls_5pct_up": ("wheel", {"calls": {"min_over_basis_pct": 5}}, True),
    "ladder": ("wheel_ladder", {}, True),
    "dynamic": ("wheel_dynamic", {}, True),
    "pause": ("wheel", {"regime": PAUSE}, True),
    "lone_dips": ("wheel", {"regime": PAUSE, "day": {"min_excess_21d_pct": None,
                                                     "min_down_move_sigma": 1.0}}, True),
    # Added after the first tables showed the account mostly idle.
    "fewer_filters": ("wheel", {"entry": {"min_iv_rank": 0}, "timing": {
        "min_iv_rv_ratio": None, "max_vix": None, "min_vix_rank": None}}, True),
    "nolimit_puts_only": ("assign_hold", {"calls": None}, False),
    "nolimit_wheel": ("assign_hold", {}, False),
}


def variant(name):
    source, changes, tracked = VARIANTS[name]
    rules = load_rules(ROOT / "strategies" / f"{source}.toml")
    raw = copy.deepcopy(rules.raw)
    for section, values in changes.items():
        if values is None:
            raw.pop(section, None)
            continue
        target = raw.setdefault(section, {})
        for key, value in values.items():
            if value is None:
                target.pop(key, None)
            else:
                target[key] = value
    raw["paper_account"]["track"] = tracked
    return replace(rules, raw=raw, version=name)


def path_stats(world, name, start, end):
    days = [d for d in world.days if start <= d <= end]
    series = [world.close[name][world.index(d)] for d in days]
    return {"return": 100 * (series[-1] / series[0] - 1), "drawdown": backtest.drawdown_pct(series)}


def one(job):
    kind, seed, name = job
    spec = SCENARIOS.get(kind) or market.WORLDS[kind]
    world = market.generate(spec, seed)
    end = date(2026, 12, 31) if kind in SCENARIOS else market.SIM_END
    conn, last = backtest.run(world, variant(name), end=end)
    res = asdict(backtest.summarize(conn, world, last))
    res.update(kind=kind, seed=seed, variant=name, years=(last - market.SIM_START).days / 365)
    res["spy"] = path_stats(world, "SPY", market.SIM_START, last)
    stocks = [path_stats(world, s.ticker, market.SIM_START, last) for s in world.stocks]
    res["stocks"] = {k: sum(s[k] for s in stocks) / len(stocks) for k in ("return", "drawdown")}
    # Equal-weight buy and hold of the eight stocks, same start and end.
    days = world.sim_days(end=last)
    basket = [sum(world.close[s.ticker][world.index(d)] / world.close[s.ticker][world.index(days[0])]
                  for s in world.stocks) / len(world.stocks) for d in days]
    res["hold_return"] = 100 * (basket[-1] ** (1 / res["years"]) - 1)
    res["hold_drawdown"] = backtest.drawdown_pct(basket)
    if kind in FOCUS:
        t = FOCUS[kind]
        res["focus"] = path_stats(world, t, market.SIM_START, last)
        res["focus_pnl"] = sum(r["pnl"] for r in backtest.trades(conn, world, last) if r["ticker"] == t)
    conn.close()
    return res


def experiment():
    jobs = [(k, s, v) for k in (*SCENARIOS, *RANDOM) for s in SEEDS for v in VARIANTS]
    path = OUT / "wheel.jsonl"
    done = {(r["kind"], r["seed"], r["variant"]) for r in map(json.loads, path.open())} \
        if path.exists() else set()
    todo = [j for j in jobs if j not in done]
    print(f"{len(todo)} runs to do", flush=True)
    with Pool() as pool, path.open("a") as f:
        for i, res in enumerate(pool.imap_unordered(one, todo), 1):
            f.write(json.dumps(res) + "\n")
            f.flush()
            if i % 60 == 0:
                print(f"{i}/{len(todo)}", flush=True)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else float("nan")


def interval(d):
    m = mean(d)
    half = 2.26 * math.sqrt(sum((x - m) ** 2 for x in d) / (len(d) - 1) / len(d))
    return m, half


def tables(rows) -> str:
    out = []
    for kind in (*SCENARIOS, *RANDOM):
        g = [r for r in rows if r["kind"] == kind]
        if not g:
            continue
        base = {r["seed"]: r for r in g if r["variant"] == "wheel"}
        any_ = [r for r in g if r["variant"] == "wheel"]
        out.append(f"== {kind}  ({len(base)} seeds, {any_[0]['years']:.0f} year(s))")
        out.append(f"   index: {mean([r['spy']['return'] for r in any_]):+.0f}% total, worst fall "
                   f"{mean([r['spy']['drawdown'] for r in any_]):.0f}%.  average stock: "
                   f"{mean([r['stocks']['return'] for r in any_]):+.0f}%, worst fall "
                   f"{mean([r['stocks']['drawdown'] for r in any_]):.0f}%")
        if kind in FOCUS:
            out.append(f"   {FOCUS[kind]}: {mean([r['focus']['return'] for r in any_]):+.0f}% total, "
                       f"worst fall {mean([r['focus']['drawdown'] for r in any_]):.0f}%")
        out.append(f"   {'strategy':<15}{'return/yr':>10}{'worst fall':>11}{'vs wheel (95%)':>18}"
                   f"{'puts':>6}{'calls':>6}{'sold':>5}{'stuck':>6}{'in use':>7}"
                   + (f"{FOCUS[kind] + ' P&L':>11}" if kind in FOCUS else ""))
        out.append(f"   {'buy and hold':<15}{mean([r['hold_return'] for r in any_]):>9.1f}%"
                   f"{mean([r['hold_drawdown'] for r in any_]):>10.1f}%")
        for v in VARIANTS:
            vs = [r for r in g if r["variant"] == v]
            if not vs or v.startswith("nolimit"):
                continue
            cmp_ = "-"
            if v != "wheel":
                m, h = interval([r["account_return_pct"] - base[r["seed"]]["account_return_pct"]
                                 for r in vs])
                cmp_ = f"{m:+.1f} ± {h:.1f}{' *' if abs(m) > h else '  '}"
            out.append(
                f"   {v:<15}{mean([r['account_return_pct'] for r in vs]):>9.1f}%"
                f"{mean([r['max_drawdown_pct'] for r in vs]):>10.1f}%{cmp_:>18}"
                f"{mean([r['trades'] for r in vs]):>6.0f}{mean([r['calls_sold'] for r in vs]):>6.0f}"
                f"{mean([r['called_away'] for r in vs]):>5.0f}{mean([r['still_held'] for r in vs]):>6.1f}"
                f"{mean([r['invested_pct'] for r in vs]):>6.0f}%"
                + (f"{mean([r.get('focus_pnl') for r in vs]):>11,.0f}" if kind in FOCUS else ""))
        a = [r for r in g if r["variant"] == "nolimit_puts_only"]
        b = [r for r in g if r["variant"] == "nolimit_wheel"]
        if a and b:
            out.append(f"   no cash limit (as in the previous backtest): puts sold "
                       f"{mean([r['trades'] for r in a]):.0f} without calls -> "
                       f"{mean([r['trades'] for r in b]):.0f} with; P&L "
                       f"{mean([r['pnl'] for r in a]):+,.0f} -> {mean([r['pnl'] for r in b]):+,.0f}")
        out.append("")
    out.append("return/yr and worst fall are for the whole $500k account. sold = lots called away;"
               "\nstuck = lots still held at the end; in use = average share of the account in shares"
               "\nor put collateral. * = the 95% range of the difference excludes zero.")
    return "\n".join(out)


# ------------------------------------------------- intraday: market brake

def intraday_one(job):
    setting, kind, seed = job
    sc = earlier.random_scenario(kind, seed)
    share = 1.0 if setting == "market falls too" else 0.0
    sc = replace(sc, market_share=share)
    ticks = [intraday.parse_tick(t) for t in mi.session(
        sc, "DIPR", date(2026, 7, 21), 200.0, 0.34, date(2026, 8, 28), beta=1.15, seed=seed,
        iv_noise=0.002)]
    base = {"DIPR": intraday.Baseline(earlier.SIGMA, 1.15, 0.01, 500.0)}
    out = []
    for policy in ("allow", "wait_longer", "skip"):
        cfg = intraday.load_config(ROOT / "intraday.toml")
        cfg["market"]["when_falling"] = policy
        _, outcomes, _ = intraday.replay(ticks, base, cfg)
        pnl = 0.0
        traded = bool(outcomes and outcomes[0]["result"] == "fired")
        if traded:
            pnl = 100 * (outcomes[0]["sell_at_fire"] - outcomes[0]["close_ask"]) / 200.0
        out.append({"market": setting, "kind": kind, "policy": policy, "traded": traded, "pnl": pnl})
    return out


def intraday_experiment(n=200):
    kinds = ("stops", "bleeds", "cascades", "recovers")
    jobs = [(m, k, s) for m in ("only this stock", "market falls too") for k in kinds
            for s in range(n)]
    with Pool() as pool:
        rows = [r for rs in pool.map(intraday_one, jobs) for r in rs]
    out = ["Intraday: P&L to the close, % of stock price per session (no trade = 0)",
           f"{'drop type':<20}{'policy':<13}" + "".join(f"{k:>16}" for k in kinds)]
    for m in ("only this stock", "market falls too"):
        for p in ("allow", "wait_longer", "skip"):
            cells = []
            for k in kinds:
                g = [r for r in rows if (r["market"], r["policy"], r["kind"]) == (m, p, k)]
                cells.append(f"{mean([r['pnl'] for r in g]):+.2f} ({mean([r['traded'] for r in g]):.0%})")
            out.append(f"{m:<20}{p:<13}" + "".join(f"{c:>16}" for c in cells))
    out.append("(in brackets: share of sessions that traded)")
    for m in ("only this stock", "market falls too"):
        value = {k: mean([r["pnl"] for r in rows
                          if (r["market"], r["policy"], r["kind"]) == (m, "allow", k)]) for k in kinds}
        good = mean([value[k] for k in kinds if k != "cascades"])
        even = good / (good - value["cascades"])
        out.append(f"{m}: selling breaks even if {even:.0%} of such drops have a second leg "
                   "(the other three types equally likely)")
    text = "\n".join(out)
    (OUT / "wheel_intraday.txt").write_text(text + "\n")
    print(text)


def study_one(job):
    world = market.generate(market.WORLDS[job[0]], job[1])
    snap = parse_snapshot(world.snapshot(date(2027, 12, 31), daily_rows=780, strikes=(0.99, 1.0)))
    return job[0], study.observations(snap)


def study_experiment():
    with Pool() as pool:
        results = pool.map(study_one, [(w, s) for w in RANDOM for s in SEEDS])
    text = "\n\n".join(f"== {w}\n" + study.report([r for n, rs in results if n == w for r in rs])
                       for w in RANDOM)
    (OUT / "wheel_study.txt").write_text(text + "\n")
    print(text)


def report():
    text = tables([json.loads(x) for x in (OUT / "wheel.jsonl").open()])
    (OUT / "wheel.txt").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    {"run": experiment, "intraday": intraday_experiment, "study": study_experiment,
     "report": report}[sys.argv[1] if len(sys.argv) > 1 else "report"]()
