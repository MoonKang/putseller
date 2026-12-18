"""Rule and configuration experiments on synthetic worlds.

    python3 experiments/run.py daily      # rule variants x worlds x seeds (slow: ~45 min)
    python3 experiments/run.py study      # day-timing measures on each world
    python3 experiments/run.py intraday   # detector settings on random sessions
    python3 experiments/run.py report     # tables from the saved results
"""
from __future__ import annotations

import copy
import json
import math
import random
import sys
from dataclasses import asdict, replace
from datetime import date
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from putseller import backtest, intraday, study          # noqa: E402
from putseller.config import load_rules                  # noqa: E402
from putseller.mock import intraday as mi, market        # noqa: E402
from putseller.models import parse_snapshot              # noqa: E402

OUT = ROOT / "experiments" / "results"
WORLDS = ("premium", "reversion", "knives", "fair")
SEEDS = range(100, 116)

# variant -> {section: {key: value, or None to delete}}
VARIANTS = {
    "base": {},
    "trend_filter": {"entry": {"require_above_200dma": True}},
    "dip": {"day": {"max_52w_position": 0.50, "min_sessions_since_low": 3}},
    "managed_exits": {"exit": {"time_exit_dte": 21, "defend_delta": 0.50, "max_loss_multiple": 2}},
    "hold_to_expiry": {"exit": {"take_profit_pct": None}},
    "low_delta": {"entry": {"delta_min": 0.10, "delta_max": 0.20, "min_annualized_return_pct": 8}},
    "no_vol_filters": {"entry": {"min_iv_rank": 0},
                       "timing": {"min_iv_rv_ratio": None, "max_vix": None, "min_vix_rank": None}},
    "no_knife_filter": {"day": {"min_excess_21d_pct": None}},
    "unlimited_lots": {"sizing": {"max_assigned_lots_per_ticker": None}},
    "down_day": {"day": {"min_down_move_sigma": 1.0}},
}


def variant(name: str):
    base = load_rules(ROOT / "strategies" / "assign_hold.toml")
    raw = copy.deepcopy(base.raw)
    for section, changes in VARIANTS[name].items():
        for key, value in changes.items():
            if value is None:
                raw[section].pop(key, None)
            else:
                raw[section][key] = value
    return replace(base, raw=raw, version=name)


def one_run(job):
    world_name, seed, name = job
    world = market.generate(market.WORLDS[world_name], seed)
    rules = variant(name)
    conn, last = backtest.run(world, rules)
    res = asdict(backtest.summarize(conn, world, last))
    res.update(world=world_name, seed=seed, variant=name,
               hold_pct=backtest.buy_and_hold_pct(world, last))
    # Option-only result against the Black-Scholes expectation, per $ of collateral.
    edge = []
    for p in conn.execute("SELECT * FROM positions WHERE kind='pass' AND held_pnl IS NOT NULL"):
        day, expiry = date.fromisoformat(p["entry_date"]), date.fromisoformat(p["expiry"])
        q = world.put(p["ticker"], day, expiry, p["strike"])
        t = (expiry - day).days / 365
        mid = (q["bid"] + q["ask"]) / 2
        expected = 100 * (p["entry_credit"] - mid * math.exp(market.RATE * t))
        edge.append((p["held_pnl"] - expected) / (100 * p["strike"]))
    res["excess_over_fair"] = sum(edge) / len(edge) if edge else None
    conn.close()
    return res


def daily_experiment():
    jobs = [(w, s, v) for w in WORLDS for s in SEEDS
            for v in (VARIANTS if w != "fair" else ("base", "managed_exits", "hold_to_expiry"))]
    path = OUT / "daily.jsonl"
    done = set()
    if path.exists():
        done = {(r["world"], r["seed"], r["variant"]) for r in map(json.loads, path.open())}
    todo = [j for j in jobs if j not in done]
    print(f"{len(todo)} runs to do", flush=True)
    with Pool() as pool, path.open("a") as f:
        for i, res in enumerate(pool.imap_unordered(one_run, todo), 1):
            f.write(json.dumps(res) + "\n")
            f.flush()
            if i % 40 == 0:
                print(f"{i}/{len(todo)}", flush=True)


def study_one(job):
    world = market.generate(market.WORLDS[job[0]], job[1])
    snap = parse_snapshot(world.snapshot(date(2027, 12, 31), daily_rows=780, strikes=(0.99, 1.0)))
    return job[0], [{"m": r["metrics"], "forward": r["forward"], "below": r["below"]}
                    for r in study.observations(snap)]


def study_experiment():
    text = []
    with Pool() as pool:
        results = pool.map(study_one, [(w, s) for w in WORLDS for s in SEEDS])
    for w in WORLDS:
        rows = [r for name, rs in results if name == w for r in rs]
        rows = [{"metrics": r["m"], "forward": r["forward"], "below": r["below"]} for r in rows]
        text.append(f"== {w} ({len(SEEDS)} seeds)\n{study.report(rows)}\n")
    (OUT / "study.txt").write_text("\n".join(text))
    print("\n".join(text))


# ------------------------------------------------------------------ intraday

KINDS = ("stops", "bleeds", "cascades", "recovers", "quiet")
WAITS = (10, 15, 30)
SIGMA = 0.018                     # the stock's normal daily volatility in these sessions


def random_scenario(kind: str, seed: int) -> mi.Scenario:
    rng = random.Random(f"{kind}:{seed}")
    walk, x = [], 0.0
    for _ in range(mi.MINUTES):
        walk.append(x)
        x += rng.gauss(0, 100 * SIGMA / math.sqrt(390))
    if kind == "quiet":
        price = tuple(enumerate(walk))
        iv = tuple((m, -0.006 * v + 0.0) for m, v in enumerate(walk))
        return mi.Scenario(kind, "", price, iv, ())
    start, length = rng.randint(40, 240), rng.randint(5, 20)
    size = rng.uniform(2.5, 6.0)
    jump = size * rng.uniform(0.020, 0.032)
    end = start + length
    after = {
        "stops": [(end + 20, -size * 1.02, jump * .65), (390, -size * rng.uniform(.7, 1.05), jump * .3)],
        "bleeds": [(end + 20, -size * 1.05, jump * .6), (390, -size * rng.uniform(1.2, 1.6), jump * .35)],
        "cascades": [(end + rng.randint(8, 30), -size * .97, jump * .65),
                     (end + 50, -size * rng.uniform(1.8, 2.4), jump * 1.6),
                     (390, -size * 2.1, jump * 1.2)],
        "recovers": [(end + rng.randint(5, 30), -size * .3, jump * .15),
                     (390, -size * rng.uniform(-.1, .3), 0.0)],
    }[kind]
    points = [(0, 0.0, 0.0), (start, 0.0, 0.0), (end, -size, jump), *after]

    def series(i):
        path = tuple((p[0], p[i]) for p in points)
        return [mi._interp(path, m) for m in range(mi.MINUTES)]

    price, iv, own = series(1), series(2), []
    x = 0.0
    for _ in range(mi.MINUTES):
        x = 0.9 * x + rng.gauss(0, 0.05)                # wiggle around the script, in percent
        own.append(x)
    return mi.Scenario(kind, "", tuple((m, price[m] + own[m]) for m in range(mi.MINUTES)),
                       tuple(enumerate(iv)), ())


SETTINGS = {
    "default": {},
    "quiet 3 min": {"fire": {"quiet_minutes": 3}},
    "quiet 10 min": {"fire": {"quiet_minutes": 10}},
    "quiet 20 min": {"fire": {"quiet_minutes": 20}},
    "no IV easing": {"fire": {"iv_off_peak": 0.0}},
    "IV off peak 3pt": {"fire": {"iv_off_peak": 0.03}},
    "arm 2 sigma": {"arm": {"move_sigma": 2.0}},
    "arm 4 sigma": {"arm": {"move_sigma": 4.0}},
    "no IV jump needed": {"arm": {"min_iv_jump": -1.0}},
}


def intraday_one(job):
    kind, seed = job
    sc = random_scenario(kind, seed)
    day, expiry = date(2026, 7, 21), date(2026, 8, 28)
    ticks = [intraday.parse_tick(t) for t in mi.session(
        sc, "DIPR", day, 200.0, 0.34, expiry, beta=1.15, seed=seed, iv_noise=0.002)]
    base = {"DIPR": intraday.Baseline(SIGMA, 1.15)}
    default = intraday.load_config(ROOT / "intraday.toml")
    out = []
    for name, changes in SETTINGS.items():
        cfg = copy.deepcopy(default)
        for section, values in changes.items():
            cfg[section].update(values)
        events, outcomes, _ = intraday.replay(ticks, base, cfg)
        first = outcomes[0] if outcomes else None
        row = {"kind": kind, "seed": seed, "setting": name, "armed": bool(first),
               "fired": bool(first and first["result"] == "fired")}
        if first:
            # Percent of strike, marked at the closing ask.
            strike = next(e for e in events if e.kind == "armed").put.strike
            row["arm_pnl"] = 100 * (first["sell_at_arm"] - first["close_ask"]) / strike
            # Control: ignore the slowdown logic and just sell N minutes after arming.
            for wait in WAITS:
                later = next((t for t in ticks if (t.t - first["armed"]).total_seconds() >= 60 * wait),
                             ticks[-1])
                put = next(e for e in events if e.kind == "armed").put
                row[f"wait{wait}_pnl"] = 100 * (later.find(put.key).bid - first["close_ask"]) / strike
            if row["fired"]:
                row["fire_pnl"] = 100 * (first["sell_at_fire"] - first["close_ask"]) / strike
        out.append(row)
    return out


def intraday_experiment(n: int = 200):
    with Pool() as pool:
        rows = [r for rs in pool.map(intraday_one, [(k, s) for k in KINDS for s in range(n)])
                for r in rs]
    (OUT / "intraday.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(intraday_tables(rows))


def mean(xs):
    return sum(xs) / len(xs) if xs else float("nan")


def intraday_tables(rows) -> str:
    out = ["Default settings, P&L to the close as % of strike (first setup of each session)",
           f"{'session type':<12}{'n':>5}{'armed':>8}{'fired':>8}{'arm, all':>10}"
           f"{'arm, if fired':>15}{'fire':>8}{'fire - arm':>12}"]
    for k in KINDS:
        g = [r for r in rows if r["kind"] == k and r["setting"] == "default"]
        a, f = [r for r in g if r["armed"]], [r for r in g if r["fired"]]
        out.append(f"{k:<12}{len(g):>5}{len(a) / len(g):>8.0%}{len(f) / len(g):>8.0%}"
                   f"{mean([r['arm_pnl'] for r in a]):>10.2f}{mean([r['arm_pnl'] for r in f]):>15.2f}"
                   f"{mean([r['fire_pnl'] for r in f]):>8.2f}"
                   f"{mean([r['fire_pnl'] - r['arm_pnl'] for r in f]):>12.2f}")
    out += ["", "Control: does the slowdown logic beat a plain timer? (all armed sessions, % of strike)",
            f"{'session type':<12}{'fire rule':>10}" + "".join(f"{f'wait {w} min':>13}" for w in WAITS)]
    pooled = [r for r in rows if r["setting"] == "default" and r["armed"]]
    for k in (*KINDS[:-1], "all spikes"):
        g = [r for r in pooled if r["kind"] == k or k == "all spikes"]
        out.append(f"{k:<12}{mean([r.get('fire_pnl', 0) for r in g]):>10.2f}"
                   + "".join(f"{mean([r[f'wait{w}_pnl'] for r in g]):>13.2f}" for w in WAITS))
    out += ["", "Settings, with the four spike types equally likely (P&L per session, % of strike;"
            " no trade = 0)",
            f"{'setting':<20}{'sell at arm':>12}{'sell at fire':>13}{'fired: stops':>14}"
            f"{'cascades':>10}{'quiet days armed':>18}{'quiet fired':>12}"]
    for s in SETTINGS:
        g = [r for r in rows if r["setting"] == s]
        spikes = [r for r in g if r["kind"] != "quiet"]
        quiet = [r for r in g if r["kind"] == "quiet"]
        share = lambda k, key: mean([r[key] for r in g if r["kind"] == k])
        out.append(f"{s:<20}{mean([r.get('arm_pnl', 0) for r in spikes]):>12.3f}"
                   f"{mean([r.get('fire_pnl', 0) for r in spikes]):>13.3f}"
                   f"{share('stops', 'fired'):>14.0%}{share('cascades', 'fired'):>10.0%}"
                   f"{mean([r['armed'] for r in quiet]):>18.1%}{mean([r['fired'] for r in quiet]):>12.1%}")
    return "\n".join(out)


def daily_tables(rows) -> str:
    out = []
    for w in WORLDS:
        g = [r for r in rows if r["world"] == w]
        if not g:
            continue
        base = {r["seed"]: r for r in g if r["variant"] == "base"}
        out.append(f"== {w}: {len(base)} seeds, two simulated years each; buy-and-hold "
                   f"{mean([r['hold_pct'] for r in base.values()]):.1f}%/yr")
        out.append(f"{'variant':<17}{'trades':>7}{'win':>6}{'assigned':>9}{'P&L $':>9}"
                   f"{'ret %/yr':>9}{'worst $':>9}{'avg coll $':>11}"
                   f"{'P&L vs base (95% CI)':>27}{'ret vs base (95% CI)':>24}")
        for v in VARIANTS:
            vs = [r for r in g if r["variant"] == v and r["trades"]]
            if not vs:
                continue

            def diff(key, spec):
                d = [r[key] - base[r["seed"]][key] for r in vs if base[r["seed"]]["trades"]]
                if v == "base" or len(d) < 2:
                    return "-"
                m = mean(d)
                half = 2.13 * math.sqrt(sum((x - m) ** 2 for x in d) / (len(d) - 1) / len(d))
                flag = " *" if abs(m) > half else "  "
                return f"{m:{spec}} ± {half:{spec.lstrip('+')}}{flag}"

            out.append(
                f"{v:<17}{mean([r['trades'] for r in vs]):>7.0f}{mean([r['win_rate'] for r in vs]):>6.0%}"
                f"{mean([r['assigned'] for r in vs]):>9.1f}{mean([r['pnl'] for r in vs]):>9.0f}"
                f"{mean([r['return_pct'] for r in vs]):>9.1f}{mean([r['worst'] for r in vs]):>9.0f}"
                f"{mean([r['avg_collateral'] for r in vs]):>11.0f}"
                f"{diff('pnl', '+.0f'):>27}{diff('return_pct', '+.1f'):>24}")
        if w == "fair":
            for v in ("base", "managed_exits", "hold_to_expiry"):
                e = [r["excess_over_fair"] for r in g if r["variant"] == v
                     and r["excess_over_fair"] is not None]
                m = mean(e)
                half = 2.13 * math.sqrt(sum((x - m) ** 2 for x in e) / (len(e) - 1) / len(e))
                out.append(f"  N0 {v}: held-to-expiry P&L minus fair-value expectation = "
                           f"{100 * m:+.3f}% ± {100 * half:.3f}% of strike per trade")
        out.append("")
    out.append("* = 95% interval excludes zero. With about 27 comparisons, expect one or two by luck.")
    return "\n".join(out)


def report():
    text = []
    if (OUT / "daily.jsonl").exists():
        text.append(daily_tables([json.loads(x) for x in (OUT / "daily.jsonl").open()]))
        (OUT / "daily.txt").write_text(text[-1] + "\n")
    if (OUT / "intraday.jsonl").exists():
        text.append(intraday_tables([json.loads(x) for x in (OUT / "intraday.jsonl").open()]))
        (OUT / "intraday.txt").write_text(text[-1] + "\n")
    print("\n\n".join(text))


if __name__ == "__main__":
    {"daily": daily_experiment, "study": study_experiment, "intraday": intraday_experiment,
     "report": report}[sys.argv[1] if len(sys.argv) > 1 else "report"]()
