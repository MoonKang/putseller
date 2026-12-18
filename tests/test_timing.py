import math
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

from putseller import daily, intraday, paper, report, screen, store, study, watch
from putseller.config import load_rules
from putseller.models import parse_snapshot

ROOT = Path(__file__).resolve().parent.parent
RULES = load_rules(ROOT / "rules.toml")
CFG = intraday.load_config(ROOT / "intraday.toml")
TODAY = date(2026, 11, 17)


def history(closes, end=TODAY):
    """Consecutive weekdays ending the day before `end`."""
    days, d = [], end
    while len(days) < len(closes):
        d -= timedelta(days=1)
        if d.weekday() < 5:
            days.append(d)
    return list(zip(reversed(days), closes))


def wave(n, start=100.0, amp=0.01):
    out, p = [], start
    for i in range(n):
        p *= 1 + amp * math.sin(i * 1.7)
        out.append(p)
    return out


def rows(h):
    return [[d.isoformat(), c] for d, c in h]


def snapshot(day=TODAY, price=62.0, earnings="2027-02-10", puts=None, daily_closes=None):
    h = history(daily_closes or wave(300, 62.0), day)
    return parse_snapshot({
        "taken_at": f"{day}T10:30:00-05:00",
        "account": {"portfolio_value": 100000, "cash": 60000},
        "market": {"benchmark": {"ticker": "SPY", "price": 500.0, "daily": rows(history(wave(300, 500), day))}},
        "tickers": [{"ticker": "KO", "sector": "Staples", "price": price, "next_earnings": earnings,
                     "daily": rows(h), "puts": puts if puts is not None else [
                         {"expiry": "2026-12-18", "strike": 60.0, "bid": 0.78, "ask": 0.82,
                          "open_interest": 5100, "delta": -0.25, "iv": 0.22}]}],
    })


class Daily(unittest.TestCase):
    def test_position_in_range_and_sessions_since_low(self):
        closes = [100.0] * 100 + [80.0] + [100.0] * 100 + [120.0] + [100.0] * 60
        closes[-3] = 90.0
        m = daily.compute("X", 100.0, history(closes), TODAY)
        self.assertAlmostEqual(m.position_52w, 0.5)
        self.assertEqual(m.sessions_since_low, 3)

    def test_table_renders_full_and_missing_rows(self):
        full = daily.compute("X", 100.0, history(wave(300)), TODAY, 500.0, history(wave(300, 500)))
        self.assertIsNotNone(full.score)
        text = daily.table([full, daily.DayMetrics("Y")])
        self.assertIn("X", text)
        self.assertIn("Y", text)

    def test_short_history_gives_no_52_week_figure(self):
        m = daily.compute("X", 100.0, history(wave(100)), TODAY)
        self.assertIsNone(m.position_52w)
        self.assertIsNone(m.score)

    def test_future_rows_are_ignored(self):
        h = history(wave(300))
        a = daily.compute("X", 100.0, h, TODAY)
        b = daily.compute("X", 100.0, h + [(TODAY, 1.0), (TODAY + timedelta(1), 999.0)], TODAY)
        self.assertEqual(a, b)

    def test_beta_and_excess(self):
        market = wave(300, 500)
        stock = [100.0]
        for a, b in zip(market, market[1:]):
            stock.append(stock[-1] * (1 + 2 * (b / a - 1)))
        m = daily.compute("X", stock[-1], history(stock), TODAY, market[-1], history(market))
        self.assertAlmostEqual(m.beta, 2.0, places=6)
        self.assertAlmostEqual(m.excess_21d, m.return_21d - 2 * m.market_return_21d)

    def test_misaligned_market_history_is_not_compared(self):
        m = daily.compute("X", 100, history(wave(300)), TODAY, 500, history(wave(300, 500))[:-1])
        self.assertIsNone(m.beta)
        self.assertIn("not compared", m.note)

    def test_unadjusted_split_is_refused(self):
        closes = wave(200, 400) + wave(100, 100)
        self.assertIsNone(daily.compute("X", 100, history(closes), TODAY).position_52w)

    def test_contexts(self):
        self.assertEqual(daily.classify(-.10, -.08, .00), "market_selloff")
        self.assertEqual(daily.classify(-.15, -.08, -.07), "company_specific")
        self.assertEqual(daily.classify(.01, -.08, .09), "relative_strength")
        self.assertEqual(daily.classify(.02, .01, .01), "steady")

    def test_snapshot_derives_closes_and_sma(self):
        t = snapshot().tickers["KO"]
        self.assertEqual(len(t.closes), 21)
        self.assertIsNotNone(t.sma200)

    def test_unordered_history_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_snapshot({"taken_at": "2026-11-17T10:00:00", "account": {"portfolio_value": 1, "cash": 1},
                            "tickers": [{"ticker": "A", "price": 1, "daily": [["2026-01-02", 1], ["2026-01-01", 1]]}]})

    def test_study_runs_on_long_history(self):
        s = snapshot(daily_closes=wave(400))
        s = replace(s, benchmark_daily=tuple(history(wave(400, 500))))
        r = study.observations(s)
        self.assertTrue(r)
        self.assertIn("all days", study.report(r))
        self.assertIn("Not enough", study.report([]))


class RulesAndAssignment(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_unknown_earnings_blocks(self):
        result = paper.run(self.conn, snapshot(earnings=None), RULES)
        self.assertNotIn("pass", result.verdicts)
        self.assertIn("required but unknown",
                      self.conn.execute("SELECT checks_json FROM evaluations").fetchone()[0])

    def test_day_filter_blocks_only_when_configured(self):
        strict = replace(RULES, raw={**RULES.raw, "day": {"max_52w_position": -1}})
        paper.run(self.conn, snapshot(), strict)
        self.assertIn("range_position",
                      self.conn.execute("SELECT failed_rules FROM evaluations").fetchone()[0])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM day_signals").fetchone()[0], 1)

    def test_in_the_money_put_is_held_then_assigned_and_marked(self):
        paper.run(self.conn, snapshot(), RULES)
        itm = [{"expiry": "2026-12-18", "strike": 60.0, "bid": 3.0, "ask": 3.1, "delta": -0.8}]
        r = paper.run(self.conn, snapshot(date(2026, 11, 20), 57.0, puts=itm), RULES)
        self.assertEqual(r.exits, [])                       # no defend or stop-loss
        r = paper.run(self.conn, snapshot(date(2026, 12, 18), 56.0, puts=[]), RULES)
        self.assertEqual(r.exits[0]["reason"], "assigned")
        paper.run(self.conn, snapshot(date(2026, 12, 21), 58.0, puts=[]), RULES)
        a = self.conn.execute("SELECT * FROM assignments").fetchone()
        self.assertAlmostEqual(a["cost_basis"], 59.22)
        self.assertEqual(a["last_price"], 58.0)
        self.assertIn("Assigned paper shares", report.format_report(self.conn))
        later = [{"expiry": "2027-01-22", "strike": 55.0, "bid": 0.7, "ask": 0.72,
                  "open_interest": 900, "delta": -0.22}]
        paper.run(self.conn, snapshot(date(2026, 12, 22), 58.0, puts=later), RULES)
        self.assertIn("assigned_shares", self.conn.execute(
            "SELECT failed_rules FROM evaluations ORDER BY id DESC").fetchone()[0])

    def test_every_rules_file_loads(self):
        for f in [ROOT / "rules.toml", *(ROOT / "strategies").glob("*.toml")]:
            load_rules(f)


class Valuation(unittest.TestCase):
    def stock(self, **m):
        base = {k: None for k in screen.COLUMNS}
        base.update(roe=.2, net_margin=.2, forward_pe=20.0, fcf_yield=.04)
        base.update(m)
        return screen.Stock(m.pop("t", "X"), "X", "Tech", base)

    def test_valuation_limits_and_moat_override(self):
        c = {"min_net_margin": .05, "max_forward_pe": 30, "min_fcf_yield": 0,
             "moat_overrides": {"X": "why"}}
        self.assertEqual(screen.check(self.stock(net_margin=.03), c), [])
        self.assertEqual(screen.check(self.stock(forward_pe=-5.0, fcf_yield=None), c),
                         ["fcf_yield", "forward_pe"])

    def test_quality_value_prefers_cheaper_better(self):
        good = self.stock(roe=.4, net_margin=.3, forward_pe=12.0, fcf_yield=.08)
        good.ticker = "G"
        score = screen.quality_value([good, self.stock()])
        self.assertGreater(score["G"], score["X"])


def tick(minute, price, iv, bid, ask=None, market=500.0, delta=-0.25):
    t = datetime.fromisoformat("2026-11-17T10:00:00-05:00") + timedelta(minutes=minute)
    return intraday.parse_tick({"t": t.isoformat(), "ticker": "KO", "price": price, "market": market,
                                "puts": [{"expiry": "2026-12-18", "strike": 60.0, "bid": bid,
                                          "ask": ask or round(bid * 1.04, 3), "iv": iv,
                                          "delta": delta, "open_interest": 5000}]})


def crash_then_slow(final_iv=0.29):
    ticks = [tick(i, 64.0, 0.22, 0.50) for i in range(10)]
    ticks += [tick(10 + i, 64.0 - 0.4 * (i + 1), 0.22 + 0.025 * (i + 1), 0.5 + 0.25 * (i + 1))
              for i in range(5)]                                   # fast fall to 62.0
    ticks += [tick(15 + i, 62.0 + 0.01 * i, final_iv, 1.40) for i in range(10)]
    return ticks


BASE = intraday.Baseline(daily_sigma=0.012, beta=0.6)


class Velocity(unittest.TestCase):
    def run_ticks(self, ticks, cfg=CFG):
        d = intraday.Detector("KO", BASE, cfg)
        return [e for e in map(d.feed, ticks) if e]

    def test_arms_on_spike_and_fires_once_it_slows(self):
        events = self.run_ticks(crash_then_slow())
        self.assertEqual([e.kind for e in events], ["armed", "fired"])
        armed, fired = events
        self.assertGreaterEqual(fired.t - datetime.fromisoformat("2026-11-17T10:14:00-05:00"),
                                timedelta(minutes=5))
        self.assertEqual(armed.base_put.bid, 0.50)

    def test_never_fires_while_still_making_lows(self):
        ticks = crash_then_slow()[:15]
        ticks += [tick(15 + i, 62.0 - 0.05 * (i + 1), 0.33, 1.5) for i in range(20)]
        self.assertEqual([e.kind for e in self.run_ticks(ticks)], ["armed"])

    def test_drops_setup_when_premium_is_gone(self):
        self.assertEqual([e.kind for e in self.run_ticks(crash_then_slow(0.225))][-1], "dropped")

    def test_wide_spread_does_not_fire(self):
        ticks = crash_then_slow()[:15] + [tick(15 + i, 62.0, 0.29, 1.0, 1.6) for i in range(10)]
        self.assertEqual([e.kind for e in self.run_ticks(ticks)], ["armed"])

    def test_slow_drift_and_drop_without_iv_jump_do_not_arm(self):
        drift = [tick(i, 64 - 0.03 * i, 0.22 + 0.001 * i, 0.5) for i in range(60)]
        self.assertEqual(self.run_ticks(drift), [])
        flat_iv = [tick(i, 64 if i < 10 else 62, 0.22, 0.5) for i in range(20)]
        self.assertEqual(self.run_ticks(flat_iv), [])

    def test_stock_specific_mode_ignores_market_wide_drop(self):
        cfg = {**CFG, "arm": {**CFG["arm"], "require_stock_specific": True}}
        ticks = [tick(i, 64, 0.22, 0.5) for i in range(10)]
        ticks += [tick(10, 62.0, 0.30, 1.4, market=500 * (62 / 64) ** (1 / 0.6))]
        self.assertEqual(self.run_ticks(ticks, cfg), [])
        self.assertEqual(len(self.run_ticks(ticks)), 1)

    def test_data_gap_resets(self):
        ticks = crash_then_slow()[:15] + [tick(40 + i, 62.0, 0.29, 1.4) for i in range(10)]
        self.assertEqual([e.kind for e in self.run_ticks(ticks)], ["armed"])

    def test_replay_compares_entries(self):
        events, outcomes, skipped = intraday.replay(crash_then_slow(), {"KO": BASE}, CFG)
        self.assertEqual(outcomes[0]["result"], "fired")
        self.assertIn("Entry comparison", intraday.format_replay(events, outcomes, skipped))
        self.assertEqual(intraday.replay(crash_then_slow(), {}, CFG)[2], ["KO"])

    def test_watch_records_alerts_and_survives_a_failed_poll(self):
        feed = iter([None] + crash_then_slow())
        clock = [datetime.fromisoformat("2026-11-17T09:59:00-05:00")]
        out = []

        def poll():
            x = next(feed, "end")
            if x == "end":
                clock[0] = clock[0].replace(hour=17)
                return []
            if x is None:
                raise OSError("boom")
            return [x]

        def sleep(s):
            if clock[0].hour < 17:
                clock[0] += timedelta(seconds=s)

        with tempfile.TemporaryDirectory() as d:
            watch.watch(poll, snapshot(), RULES, CFG, Path(d), sleep, lambda: clock[0], out.append,
                        watch.log_history(Path(d) / "none.db", RULES))
            recorded = intraday.load_ticks([Path(d) / "2026-11-17.jsonl"])
        self.assertEqual(len(recorded), 25)
        text = "\n".join(out)
        self.assertIn("poll failed", text)
        self.assertIn("FIRED", text)
        self.assertIn("Nothing was ordered", text)


try:
    import ib_async
except ImportError:
    ib_async = None


@unittest.skipIf(ib_async is None, "ib_async not installed")
class IbkrFeed(unittest.TestCase):
    """Uses real ib_async data classes behind a stand-in connection (no TWS)."""

    class FakeIB:
        def qualifyContracts(self, *cs):
            for i, c in enumerate(cs):
                c.conId = i + 1
            return list(cs)

        def reqTickers(self, c):
            px = {"KO": 62.0, "SPY": 500.0, "VIX": 18.0}[c.symbol]
            return [self.ticker(c, last=px, close=px)]

        @staticmethod
        def ticker(c, **values):
            t = ib_async.Ticker(contract=c)     # the constructor resets price fields
            for k, v in values.items():
                setattr(t, k, v)
            return t

        def reqHistoricalData(self, c, *a):
            return [ib_async.BarData(date=d, close=v) for d, v in history(wave(300, 62))]

        def reqContractDetails(self, c):
            return [ib_async.ContractDetails(industry="Consumer")]

        def reqSecDefOptParams(self, *a):
            return [ib_async.OptionChain("SMART", 1, "KO", "100", ["20261218", "20270319"],
                                         [40.0] + [50.0 + i for i in range(20)])]

        def reqMktData(self, c, *a):
            g = ib_async.OptionComputation(0, impliedVol=0.22, delta=-0.25)
            return self.ticker(c, bid=0.78, ask=0.82, putOpenInterest=900, modelGreeks=g)

        def cancelMktData(self, c):
            pass

        def sleep(self, s):
            pass

        def accountSummary(self):
            return [ib_async.AccountValue("U", t, "100000", "USD", "") for t in ("NetLiquidation", "TotalCashValue")]

        def portfolio(self):
            return []

    def setUp(self):
        from putseller.feeds import ibkr
        self.ibkr = ibkr
        self.feed = ibkr.Feed(ibkr.load_config(ROOT / "ibkr.toml"), ib=self.FakeIB(), api=ib_async,
                              now=lambda: datetime(2026, 11, 17, 10, 30, tzinfo=ibkr.NEW_YORK))

    def test_snapshot_parses_and_runs(self):
        raw = self.feed.snapshot(["KO"], earnings={"KO": "2027-02-09"},
                                 extra_contracts={("KO", date(2027, 3, 19), 40.0)})
        snap = parse_snapshot(raw)
        t = snap.tickers["KO"]
        self.assertIsNotNone(t.find_put(date(2027, 3, 19), 40.0))
        self.assertEqual(snap.benchmark, "SPY")
        conn = store.connect(":memory:")
        self.addCleanup(conn.close)
        self.assertTrue(paper.run(conn, snap, RULES).day)

    def test_watch_list_and_ticks(self):
        watched = self.feed.watch_list(["KO"], 30, 45)
        self.assertEqual(len(watched["KO"]), 8)
        (t,) = self.feed.ticks(watched)
        self.assertEqual(len(t.puts), 8)

    def test_tracked_reads_paper_logs(self):
        with tempfile.TemporaryDirectory() as d:
            conn = store.connect(Path(d) / "paper.db")
            paper.run(conn, snapshot(), RULES)
            conn.close()
            need = self.ibkr.tracked([Path(d) / "paper.db"])
        self.assertEqual(need["tickers"], {"KO"})
        self.assertEqual(len(need["puts"]), 1)


if __name__ == "__main__":
    unittest.main()
