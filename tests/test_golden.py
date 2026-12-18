"""Checks against the synthetic golden dataset and simulated histories.

Expectations here are stated from how the data was built, and accounting is
recomputed independently of the engine under test.
"""
import csv
import io
import json
import math
import random
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import NormalDist
from unittest import mock

from putseller import __main__ as cli
from putseller import backtest, bs, daily, intraday, paper, screen, store, watch
from putseller.config import load_rules
from putseller.mock import fundamentals, golden, market
from putseller.mock import intraday as mock_intraday
from putseller.models import load_snapshot, parse_snapshot

ROOT = Path(__file__).resolve().parent.parent
GOLD = ROOT / "data" / "mock" / "golden"
CFG = intraday.load_config(ROOT / "intraday.toml")
RULES = load_rules(GOLD / "rules.toml")
WORLD = market.generate(market.GOLDEN, golden.SEED)


def textbook_put(s, k, t, r, v):
    """Black-Scholes written separately from putseller.bs."""
    n = NormalDist().cdf
    d1 = (math.log(s / k) + (r + v * v / 2) * t) / (v * math.sqrt(t))
    return k * math.exp(-r * t) * n(v * math.sqrt(t) - d1) - s * n(-d1)


class GoldenData(unittest.TestCase):
    def check_quotes(self, day, price, puts):
        for p in puts:
            dte = (date.fromisoformat(p["expiry"]) - day).days
            fair = textbook_put(price, p["strike"], dte / 365, market.RATE, p["iv"])
            mid = (p["bid"] + p["ask"]) / 2
            if p["bid"] > 0:
                self.assertLessEqual(abs(mid - fair), 0.0051, p)
            else:
                self.assertLess(fair, 0.02, p)          # only worthless puts get a zero bid
            self.assertTrue(p["bid"] <= round(fair, 2) <= p["ask"], p)
        return len(puts)

    def test_files_on_disk_are_what_the_generator_makes(self):
        for name, text in golden.files(ROOT).items():
            self.assertEqual((GOLD / name).read_text(), text, f"{name}: run `putseller mock`")

    def test_every_option_quote_is_black_scholes(self):
        n = 0
        for path in sorted((GOLD / "snapshots").glob("*.json")):
            raw = json.loads(path.read_text())
            day = date.fromisoformat(raw["taken_at"][:10])
            for t in raw["tickers"]:
                n += self.check_quotes(day, t["price"], t["puts"])
        for path in sorted((GOLD / "intraday").glob("*.jsonl")):
            for line in path.read_text().splitlines():
                tick = json.loads(line)
                n += self.check_quotes(golden.SPIKE_DAY, tick["price"], tick["puts"])
        self.assertGreater(n, 20000)

    def test_chains_have_no_strike_arbitrage(self):
        raw = json.loads((GOLD / "snapshots" / "2026-04-24.json").read_text())
        for t in raw["tickers"]:
            by_expiry = {}
            for p in t["puts"]:
                by_expiry.setdefault(p["expiry"], []).append((p["strike"], (p["bid"] + p["ask"]) / 2))
            for quotes in by_expiry.values():
                mids = [m for _, m in sorted(quotes)]
                self.assertTrue(all(b >= a - 0.011 for a, b in zip(mids, mids[1:])), t["ticker"])

    def test_engine_recovers_implied_vol_from_the_mid(self):
        t = load_snapshot(GOLD / "snapshots" / "2026-07-21.json").tickers["DIPR"]
        checked = 0
        for p in t.puts:
            if p.mid < 1:
                continue
            iv = bs.implied_vol(p.mid, t.price, p.strike,
                                (p.expiry - date(2026, 7, 21)).days / 365, market.RATE)
            self.assertAlmostEqual(iv, p.iv, delta=0.003)
            checked += 1
        self.assertGreater(checked, 20)

    def test_values_are_in_reasonable_ranges(self):
        rows = list(csv.DictReader(io.StringIO((GOLD / "prices.csv").read_text())))
        for name in (market.BENCH, *market.TICKERS):
            series = [float(r[name]) for r in rows]
            self.assertTrue(all(20 < x < 1000 for x in series), name)
            self.assertLess(max(abs(b / a - 1) for a, b in zip(series, series[1:])), 0.20, name)
        self.assertTrue(all(8 < float(r["VIX"]) < 80 for r in rows))


class GoldenScenarios(unittest.TestCase):
    def metrics(self, day):
        snap = load_snapshot(GOLD / "snapshots" / f"{day}.json")
        return {n: daily.for_ticker(snap, t) for n, t in snap.tickers.items()}

    def test_market_selloff_is_recognised(self):
        m = self.metrics("2026-04-24")
        self.assertLess(m["DIPR"].market_return_21d, -0.08)
        self.assertGreaterEqual(sum(x.context == "market_selloff" for x in m.values()), 5)
        self.assertEqual(m["STDY"].context, "relative_strength")

    def test_own_dip_and_collapse_are_company_specific(self):
        self.assertEqual(self.metrics("2026-07-21")["DIPR"].context, "company_specific")
        for day in ("2026-09-30", "2026-11-27"):
            k = self.metrics(day)["KNIF"]
            self.assertEqual(k.context, "company_specific")
            self.assertLess(k.position_52w, 0.05)

    def failed_rules(self, day, rules, ticker):
        conn = store.connect(":memory:")
        self.addCleanup(conn.close)
        paper.run(conn, load_snapshot(GOLD / "snapshots" / f"{day}.json"), rules)
        return [set(r[0].split(",")) for r in conn.execute(
            "SELECT failed_rules FROM evaluations WHERE ticker = ?", (ticker,))]

    def test_falling_knife_is_blocked(self):
        failed = self.failed_rules("2026-11-27", RULES, "KNIF")
        self.assertTrue(failed)
        self.assertTrue(all("relative_strength" in f for f in failed))

    def test_illiquid_name_is_blocked(self):
        failed = self.failed_rules("2026-03-16", RULES, "THIN")
        self.assertTrue(all({"spread", "open_interest"} <= f for f in failed))

    def test_dip_rule_waits_for_the_new_lows_to_stop(self):
        dip = load_rules(ROOT / "strategies" / "dip.toml")
        dip = replace(dip, raw={**dip.raw, "universe": list(market.TICKERS)})
        self.assertTrue(all("stabilized" in f for f in self.failed_rules("2026-07-21", dip, "DIPR")))

    def test_screen_matches_the_designed_cases(self):
        cfg = screen.tomllib.loads((GOLD / "screen.toml").read_text())
        stocks = screen.load_scan(GOLD / "screen.json")
        chosen = [s.ticker for s in screen.select(stocks, cfg, list(market.TICKERS))]
        self.assertEqual({s.ticker: s.failed for s in stocks}, fundamentals.EXPECTED)
        self.assertNotIn("THIN", chosen)
        self.assertEqual(len({"TWNA", "TWNC"} & set(chosen)), 1)

    def test_intraday_scenarios_raise_the_expected_events(self):
        context = parse_snapshot(WORLD.snapshot(golden.SPIKE_DAY))
        base = watch.baselines(context)
        for sc in mock_intraday.SCENARIOS:
            with self.subTest(sc.name):
                ticks = intraday.load_ticks([GOLD / "intraday" / f"{sc.name}.jsonl"])
                events, outcomes, _ = intraday.replay(ticks, base, CFG)
                self.assertEqual(tuple(e.kind for e in events), sc.expect)
                # Every armed setup is accounted for, including ones that never resolved.
                self.assertEqual(len(outcomes), sc.expect.count("armed"))


class Simulation(unittest.TestCase):
    """Half a year through the selloff and DIPR's dip, on the real paper engine."""
    END = date(2026, 9, 30)

    @classmethod
    def setUpClass(cls):
        cls.runs = {}
        for name in ("assign_hold", "baseline"):
            rules = load_rules(ROOT / "strategies" / f"{name}.toml")
            conn, last = backtest.run(WORLD, rules, end=cls.END)
            cls.runs[name] = (rules, conn, last)

    @classmethod
    def tearDownClass(cls):
        for _, conn, _ in cls.runs.values():
            conn.close()

    def test_exits_and_settlements_match_an_independent_recomputation(self):
        for name, (rules, conn, last) in self.runs.items():
            ex, checked = rules["exit"], 0
            for p in conn.execute("SELECT * FROM positions").fetchall():
                expiry, k = date.fromisoformat(p["expiry"]), p["strike"]
                credit, want, settle = p["entry_credit"], None, None
                for d in WORLD.sim_days(date.fromisoformat(p["entry_date"]) + timedelta(1), last):
                    s = WORLD.close[p["ticker"]][WORLD.index(d)]
                    if d >= expiry:
                        intrinsic = max(k - s, 0)
                        settle = round((credit - intrinsic) * 100, 2)
                        want = want or (d, "assigned" if intrinsic else "expired", settle)
                        break
                    if want:
                        continue
                    q = WORLD.put(p["ticker"], d, expiry, k)
                    cost, dte = q["ask"], (expiry - d).days
                    reason = None
                    if "take_profit_pct" in ex and cost <= credit * (1 - ex["take_profit_pct"] / 100):
                        reason = "take_profit"
                    elif "max_loss_multiple" in ex and cost >= credit * ex["max_loss_multiple"]:
                        reason = "max_loss"
                    elif "defend_delta" in ex and (s < k or abs(q["delta"]) > ex["defend_delta"]):
                        reason = "defend"
                    elif "time_exit_dte" in ex and dte <= ex["time_exit_dte"]:
                        reason = "time_exit"
                    if reason:
                        want = (d, reason, round((credit - cost) * 100, 2))
                got = None if p["exit_date"] is None else (
                    date.fromisoformat(p["exit_date"]), p["exit_reason"], p["exit_pnl"])
                label = f"{name} {p['ticker']} {p['entry_date']} {k}"
                if want is None:
                    self.assertIsNone(got, label)
                else:
                    self.assertEqual(got[:2], want[:2], label)
                    self.assertAlmostEqual(got[2], want[2], places=2, msg=label)
                self.assertEqual(p["held_pnl"] is None, settle is None, label)
                if settle is not None:
                    self.assertAlmostEqual(p["held_pnl"], settle, places=2, msg=label)
                checked += 1
            self.assertGreater(checked, 30, name)

    def test_every_passing_entry_obeys_the_rules(self):
        for name, (rules, conn, _) in self.runs.items():
            e = rules["entry"]
            rows = conn.execute("SELECT * FROM positions WHERE kind = 'pass'").fetchall()
            self.assertTrue(rows, name)
            for p in rows:
                day, expiry = date.fromisoformat(p["entry_date"]), date.fromisoformat(p["expiry"])
                q = WORLD.put(p["ticker"], day, expiry, p["strike"])
                dte = (expiry - day).days
                self.assertEqual(p["entry_credit"], q["bid"])
                self.assertTrue(e["delta_min"] <= abs(q["delta"]) <= e["delta_max"])
                self.assertTrue(e["dte_min"] <= dte <= e["dte_max"])
                self.assertGreaterEqual(100 * q["bid"] / p["strike"] * 365 / dte,
                                        e["min_annualized_return_pct"])
                self.assertGreaterEqual(q["open_interest"], rules["liquidity"]["min_open_interest"])
                self.assertGreater(WORLD.next_earnings(p["ticker"], day), expiry)
                self.assertNotEqual(p["ticker"], "THIN")

    def test_one_assigned_lot_limit_applies_to_real_passes_only(self):
        rules, conn, _ = self.runs["assign_hold"]
        for p in conn.execute("SELECT * FROM positions WHERE kind = 'pass'").fetchall():
            held = conn.execute(
                "SELECT COUNT(*) FROM assignments a JOIN positions q ON q.id = a.position_id"
                " WHERE q.kind = 'pass' AND a.ticker = ? AND a.assigned_date <= ?"
                " AND a.position_id NOT IN (SELECT position_id FROM lot_exits WHERE exit_date <= ?)",
                (p["ticker"], p["entry_date"], p["entry_date"])).fetchone()[0]
            self.assertEqual(held, 0, p["ticker"])

    def test_future_prices_cannot_change_past_decisions(self):
        cut = date(2026, 5, 29)
        i = WORLD.index(cut)
        rng = random.Random(3)
        altered = replace(WORLD, close={n: s[:i + 1] + [x * rng.uniform(.7, 1.3) for x in s[i + 1:]]
                                        for n, s in WORLD.close.items()}, _index={})
        rules = self.runs["assign_hold"][0]
        logs = []
        for w in (WORLD, altered):
            conn, _ = backtest.run(w, rules, end=cut)
            logs.append([tuple(r) for r in conn.execute(
                "SELECT ticker, expiry, strike, entry_date, entry_credit, exit_date FROM positions")])
            conn.close()
        self.assertTrue(logs[0])
        self.assertEqual(*logs)


class FairWorld(unittest.TestCase):
    def test_fairly_priced_options_give_no_edge(self):
        """With IV equal to true volatility, a held put earns about minus its costs."""
        rules = load_rules(ROOT / "strategies" / "moderate_nofloor.toml")
        rules = replace(rules, raw={**rules.raw, "timing": {}})
        residuals = []
        for seed in range(4):
            world = market.generate(market.FAIR, seed)
            conn, _ = backtest.run(world, rules, end=date(2026, 12, 31))
            for p in conn.execute("SELECT * FROM positions WHERE held_pnl IS NOT NULL"):
                day, expiry = date.fromisoformat(p["entry_date"]), date.fromisoformat(p["expiry"])
                q = world.put(p["ticker"], day, expiry, p["strike"])
                t = (expiry - day).days / 365
                fair = textbook_put(world.close[p["ticker"]][world.index(day)], p["strike"], t,
                                    market.RATE, q["iv"])
                expected = 100 * (p["entry_credit"] - fair * math.exp(market.RATE * t))
                residuals.append((p["held_pnl"] - expected) / (100 * p["strike"]))
            conn.close()
        n = len(residuals)
        mean = sum(residuals) / n
        se = math.sqrt(sum((x - mean) ** 2 for x in residuals) / (n - 1) / n)
        self.assertGreater(n, 150)
        # Trades overlap and share a market factor, so allow a wide band.
        self.assertLess(abs(mean), 4 * se, f"mean {mean:.5f}, se {se:.5f}, n {n}")


try:
    import ib_async
except ImportError:
    ib_async = None


@unittest.skipIf(ib_async is None, "ib_async not installed")
class EndToEndWithMockBroker(unittest.TestCase):
    def feed(self, day):
        from putseller.feeds import ibkr
        from putseller.mock.mockib import MockIB
        ib = MockIB(WORLD, day)
        now = datetime(day.year, day.month, day.day, 16, tzinfo=ibkr.NEW_YORK)
        return ib, ibkr.Feed(ibkr.load_config(ROOT / "ibkr.toml"), ib=ib, api=ib_async,
                             now=lambda: now)

    def test_fetch_command_then_run_and_report(self):
        import os
        from putseller.feeds import ibkr
        day = date(2026, 4, 24)
        ib, feed = self.feed(day)
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                Path("data").mkdir()
                Path("data/earnings.toml").write_text(
                    "".join(f"{t} = {WORLD.next_earnings(t, day)}\n" for t in market.TICKERS))
                with mock.patch.object(ibkr, "Feed", lambda cfg: feed), redirect_stdout(io.StringIO()):
                    for argv in (["fetch", "--rules", str(GOLD / "rules.toml"), "--ibkr",
                                  str(ROOT / "ibkr.toml"), "--out", "s.json"],
                                 ["run", "s.json", "--rules", str(GOLD / "rules.toml")], ["report"]):
                        self.assertEqual(cli.main(argv), 0)
                snap = load_snapshot("s.json")
            finally:
                os.chdir(old)
        self.assertEqual(set(snap.tickers), set(market.TICKERS))
        self.assertEqual(ib.calls, ["connect", "market_data_type 1", "disconnect"])
        direct = load_snapshot(GOLD / "snapshots" / f"{day}.json")
        for name, t in snap.tickers.items():
            a, b = daily.for_ticker(snap, t), daily.for_ticker(direct, direct.tickers[name])
            self.assertAlmostEqual(a.score, b.score, places=6)

    def test_watch_a_spike_through_the_mock_broker(self):
        previous = WORLD.days[WORLD.index(golden.SPIKE_DAY) - 1]
        context = parse_snapshot(WORLD.snapshot(previous))
        ticks = golden.sessions(WORLD)["spike_then_base"]
        ib, feed = self.feed(golden.SPIKE_DAY)
        ib.intraday = {"DIPR": ticks[0]}
        watched = feed.watch_list(["DIPR"], 30, 45)
        # Quote the strikes the feed chose, priced along the scripted path.
        chosen = {c.strike for c in watched["DIPR"]}
        expiry = datetime.strptime(watched["DIPR"][0].lastTradeDateOrContractMonth, "%Y%m%d").date()
        sc = next(s for s in mock_intraday.SCENARIOS if s.name == "spike_then_base")
        iv = WORLD.vol["DIPR"][WORLD.index(previous)]
        for tick in ticks:
            dte = (expiry - golden.SPIKE_DAY).days
            minute = int((datetime.fromisoformat(tick["t"]) - datetime.fromisoformat(
                ticks[0]["t"])).total_seconds() // 60)
            shift = mock_intraday._interp(sc.iv_path, minute)
            tick["puts"] = [{"expiry": expiry.isoformat(), "strike": k, "open_interest": 4000,
                             **market.option_quote(tick["price"], k, dte, iv + shift, .04)}
                            for k in sorted(chosen)]
        clock = [0]
        now = lambda: datetime.fromisoformat(ticks[0]["t"]) + timedelta(minutes=clock[0])
        feed.now = now

        def poll():
            if clock[0] >= len(ticks):
                return []
            ib.intraday = {"DIPR": ticks[clock[0]]}
            return feed.ticks(watched)

        out = []
        with tempfile.TemporaryDirectory() as d:
            watch.watch(poll, context, RULES, CFG, Path(d),
                        lambda s: clock.__setitem__(0, clock[0] + 1), now, out.append)
            recorded = intraday.load_ticks([Path(d) / f"{golden.SPIKE_DAY}.jsonl"])
        live = [line.split()[2] for line in out]
        self.assertEqual(live, ["ARMED", "FIRED"])
        events, _, _ = intraday.replay(recorded, watch.baselines(context, golden.SPIKE_DAY), CFG)
        self.assertEqual([e.kind for e in events], ["armed", "fired"])
        self.assertIn("Nothing was ordered", out[-1])


if __name__ == "__main__":
    unittest.main()
