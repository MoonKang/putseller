"""Covered calls, the tracked paper account, laddering and market-falling brakes."""
import math
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from putseller import backtest, bs, intraday, paper, report, store, wheel
from putseller.config import load_rules
from putseller.mock import golden, market
from putseller.models import parse_snapshot

ROOT = Path(__file__).resolve().parent.parent
WORLD = market.generate(market.GOLDEN, golden.SEED)


def strategy(name, **sections):
    r = load_rules(ROOT / "strategies" / f"{name}.toml")
    raw = {**r.raw, "universe": ["KO"]}
    for key, value in sections.items():
        raw[key] = value
    return replace(r, raw=raw)


WHEEL = strategy("wheel", timing={}, day={})


def quote(expiry, strike, bid, **kw):
    return {"expiry": expiry, "strike": strike, "bid": bid, "ask": round(bid + 0.04, 2),
            "open_interest": 3000, **kw}


PUT = quote("2026-12-18", 60.0, 0.80, delta=-0.25, iv=0.22)


def snap(day, price, puts=(), calls=(), bench=None):
    raw = {"taken_at": f"{day}T16:00:00-05:00", "account": {"portfolio_value": 0, "cash": 0},
           "tickers": [{"ticker": "KO", "sector": "Staples", "price": price,
                        "next_earnings": "2027-06-01", "puts": list(puts), "calls": list(calls)}]}
    if bench:
        raw["market"] = {"benchmark": bench}
    return parse_snapshot(raw)


class CoveredCalls(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")
        self.addCleanup(self.conn.close)

    def assigned(self, rules=WHEEL, calls=()):
        paper.run(self.conn, snap("2026-11-17", 62.0, [PUT]), rules)
        return paper.run(self.conn, snap("2026-12-18", 58.0, calls=calls), rules)

    def test_sells_lowest_strike_at_or_above_cost_basis(self):
        calls = [quote("2027-01-22", 58.0, 1.50), quote("2027-01-22", 59.0, 1.10),
                 quote("2027-01-22", 60.0, 0.70), quote("2027-01-22", 62.5, 0.30)]
        r = self.assigned(calls=calls)
        # basis 60 - 0.80 = 59.20: 58 and 59 are below it, 60 is the first allowed.
        self.assertEqual([c["position"] for c in r.calls_opened], ["KO 2027-01-22 60C"])
        self.assertAlmostEqual(r.calls_opened[0]["basis"], 59.2)

    def test_waits_when_nothing_above_basis_pays(self):
        r = self.assigned(calls=[quote("2027-01-22", 65.0, 0.05), quote("2027-01-22", 58.0, 2.0)])
        self.assertEqual(r.calls_opened, [])
        self.assertEqual(len(r.waiting), 1)

    def test_never_sells_in_the_money_even_above_basis(self):
        calls = [quote("2027-01-22", 60.0, 6.2), quote("2027-01-22", 67.5, 0.80)]
        paper.run(self.conn, snap("2026-11-17", 62.0, [PUT]), WHEEL)
        paper.run(self.conn, snap("2026-12-18", 58.0), WHEEL)
        r = paper.run(self.conn, snap("2026-12-21", 66.0, calls=calls), WHEEL)
        self.assertEqual(r.calls_opened[0]["position"], "KO 2027-01-22 67.5C")

    def test_called_away_frees_the_cash_and_totals_add_up(self):
        self.assigned(calls=[quote("2027-01-22", 60.0, 0.70)])
        again = quote("2027-02-26", 60.0, 0.80, delta=-0.25)
        r = paper.run(self.conn, snap("2027-01-22", 63.0, [again]), WHEEL)
        self.assertEqual(r.call_exits[0]["reason"], "called_away")
        self.assertEqual(wheel.held_lots(self.conn), [])
        self.assertEqual([o["kind"] for o in r.opened], ["pass"])     # selling puts again
        # 500,000 + put 80 + call 70 - shares 6,000 + sale 6,000 + new put 80 - its ask 84
        self.assertAlmostEqual(r.account["equity"], 500_000 + 80 + 70 + 80 - 80, places=6)
        self.assertIn("1 lots called away", report.format_report(self.conn))

    def test_expired_call_keeps_shares_and_sells_another(self):
        self.assigned(calls=[quote("2027-01-22", 60.0, 0.70)])
        r = paper.run(self.conn, snap("2027-01-22", 57.0, calls=[quote("2027-02-26", 60.0, 0.50)]),
                      WHEEL)
        self.assertEqual(r.call_exits[0]["reason"], "expired")
        self.assertEqual(len(r.calls_opened), 1)
        self.assertEqual(len(wheel.held_lots(self.conn)), 1)

    def test_disabled_without_a_calls_section(self):
        rules = replace(WHEEL, raw={k: v for k, v in WHEEL.raw.items() if k != "calls"})
        r = self.assigned(rules, calls=[quote("2027-01-22", 60.0, 0.70)])
        self.assertEqual(r.calls_opened, [])

    def test_tracked_cash_limits_new_puts(self):
        small = replace(WHEEL, raw={**WHEEL.raw, "paper_account":
                                    {"portfolio_value": 5000, "cash": 5000, "track": True}})
        r = paper.run(self.conn, snap("2026-11-17", 62.0, [PUT]), small)
        self.assertNotIn("pass", r.verdicts)


class Brakes(unittest.TestCase):
    def bench(self, price):
        days = [date(2026, 11, 17) - timedelta(days=i) for i in range(40, 0, -1)]
        return {"ticker": "SPY", "price": price,
                "daily": [[d.isoformat(), 500 + (i % 2)] for i, d in enumerate(days)]}

    def run_with(self, regime, price):
        conn = store.connect(":memory:")
        self.addCleanup(conn.close)
        return paper.run(conn, snap("2026-11-17", 62.0, [PUT], bench=self.bench(price)),
                         replace(WHEEL, raw={**WHEEL.raw, "regime": regime}))

    def test_pause_blocks_only_while_the_market_falls(self):
        regime = {"when_falling": "pause", "fall_5d_pct": 4}
        self.assertIn("pass", self.run_with(regime, 501).verdicts)
        self.assertNotIn("pass", self.run_with(regime, 470).verdicts)

    def test_trickle_limit(self):
        r = self.run_with({"when_falling": "trickle", "fall_5d_pct": 4, "new_puts_per_day": 0}, 470)
        self.assertEqual([o for o in r.opened if o["kind"] == "pass"], [])

    def test_ladder_needs_a_further_fall(self):
        rules = strategy("wheel_ladder", timing={}, day={})
        conn = store.connect(":memory:")
        self.addCleanup(conn.close)
        opened = []
        for day, price, k in (("2026-11-04", 62.0, 60.0), ("2026-11-09", 61.0, 58.0),
                              ("2026-11-10", 58.0, 55.0), ("2026-11-16", 55.0, 52.5),
                              ("2026-11-18", 50.0, 47.5)):
            # Keep earlier puts quoted so they stay open.
            old = [quote("2026-12-18", x, 0.80, delta=-0.6) for x in (60.0, 55.0, 52.5) if x != k]
            r = paper.run(conn, snap(day, price, [quote("2026-12-18", k, 1.00, delta=-0.25), *old]), rules)
            opened += [day for o in r.opened if o["kind"] == "pass"]
        # 11-09 has not fallen 5%; 11-18 would be a fourth step.
        self.assertEqual(opened, ["2026-11-04", "2026-11-10", "2026-11-16"])


class IntradayMarketBrake(unittest.TestCase):
    def outcome(self, policy):
        cfg = intraday.load_config(ROOT / "intraday.toml")
        cfg["market"]["when_falling"] = policy
        ticks = intraday.load_ticks([golden_file("market_wide")])
        base = {"DIPR": intraday.Baseline(0.018, 1.1, 0.01, ticks[0].market)}
        return [e.kind for e in intraday.replay(ticks, base, cfg)[0]]

    def test_policies_on_a_market_wide_fall(self):
        self.assertEqual(self.outcome("skip"), ["armed", "dropped"])
        self.assertEqual(self.outcome("allow"), ["armed", "fired"])
        self.assertIn(self.outcome("wait_longer"), (["armed", "fired"], ["armed", "dropped"]))


def golden_file(name):
    return ROOT / "data" / "mock" / "golden" / "intraday" / f"{name}.jsonl"


class CallData(unittest.TestCase):
    def test_calls_and_puts_satisfy_parity(self):
        day = date(2026, 4, 24)
        price = WORLD.close["DIPR"][WORLD.index(day)]
        for c in WORLD.calls("DIPR", day, price):
            expiry = date.fromisoformat(c["expiry"])
            p = WORLD.put("DIPR", day, expiry, c["strike"])
            t = (expiry - day).days / 365
            lhs = (c["bid"] + c["ask"]) / 2 - (p["bid"] + p["ask"]) / 2
            self.assertAlmostEqual(lhs, price - c["strike"] * math.exp(-market.RATE * t), delta=0.011)
            self.assertAlmostEqual(c["delta"] - p["delta"], 1.0, places=5)

    def test_call_price_matches_put_price_by_parity(self):
        self.assertAlmostEqual(bs.call_price(100, 95, .1, .04, .3) - bs.put_price(100, 95, .1, .04, .3),
                               100 - 95 * math.exp(-.004), places=9)


class WheelSimulation(unittest.TestCase):
    """A tracked wheel over a year of the golden world, audited from the outside."""

    @classmethod
    def setUpClass(cls):
        cls.rules = load_rules(ROOT / "strategies" / "wheel_dynamic.toml")
        cls.conn, cls.last = backtest.run(WORLD, cls.rules, end=date(2026, 12, 31))

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def rows(self, sql):
        return self.conn.execute(sql).fetchall()

    def test_calls_respect_basis_price_and_one_per_lot(self):
        calls = self.rows("SELECT c.*, a.cost_basis, a.assigned_date, a.ticker FROM calls c"
                          " JOIN assignments a ON a.position_id = c.lot_id ORDER BY c.id")
        self.assertTrue(calls)
        ends = {}
        for c in calls:
            self.assertGreaterEqual(c["strike"], c["cost_basis"] - 1e-9)
            self.assertGreaterEqual(c["strike"], c["entry_underlying"] - 1e-9)
            self.assertGreaterEqual(c["entry_date"], c["assigned_date"])
            if c["lot_id"] in ends:
                self.assertIsNotNone(ends[c["lot_id"]])
                self.assertGreaterEqual(c["entry_date"], ends[c["lot_id"]])
            ends[c["lot_id"]] = c["exit_date"]
            if c["exit_reason"] in ("called_away", "expired"):
                day = date.fromisoformat(c["exit_date"])
                above = WORLD.close[c["ticker"]][WORLD.index(day)] > c["strike"]
                self.assertEqual(c["exit_reason"] == "called_away", above)

    def test_account_value_matches_a_separate_cash_ledger(self):
        flows = 500_000.0
        for p in self.rows("SELECT * FROM positions WHERE kind = 'pass'"):
            flows += 100 * p["entry_credit"]
            if p["exit_reason"] == "assigned":
                flows -= 100 * p["strike"]
            elif p["exit_reason"] == "take_profit":
                flows -= 100 * p["exit_cost"]
            elif p["exit_date"] is None:
                q = WORLD.put(p["ticker"], self.last, date.fromisoformat(p["expiry"]), p["strike"])
                flows -= 100 * q["ask"]
        for c in self.rows("SELECT c.*, a.ticker FROM calls c JOIN assignments a ON a.position_id"
                           " = c.lot_id JOIN positions p ON p.id = c.lot_id WHERE p.kind = 'pass'"):
            flows += 100 * c["entry_credit"]
            if c["exit_date"] is None:
                q = WORLD.call(c["ticker"], self.last, date.fromisoformat(c["expiry"]), c["strike"])
                flows -= 100 * q["ask"]
            else:
                flows -= 100 * c["exit_cost"]
        flows += 100 * sum(r["price"] for r in self.rows(
            "SELECT e.price FROM lot_exits e JOIN positions p ON p.id = e.position_id"
            " WHERE p.kind = 'pass'"))
        flows += 100 * sum(WORLD.close[x["ticker"]][WORLD.index(self.last)]
                           for x in wheel.held_lots(self.conn, kind="pass"))
        value = self.rows("SELECT value FROM equity ORDER BY scan_id DESC LIMIT 1")[0][0]
        self.assertAlmostEqual(value, flows, places=2)

    def test_cash_always_covers_open_puts(self):
        start = 500_000.0
        events = []
        for p in self.rows("SELECT * FROM positions WHERE kind = 'pass'"):
            events.append((p["entry_date"], 1, 100 * (p["entry_credit"] - p["strike"])))
            if p["exit_date"]:
                back = {"assigned": 0, "expired": p["strike"]}.get(
                    p["exit_reason"], p["strike"] - p["exit_cost"])
                events.append((p["exit_date"], 0, 100 * back))
        for c in self.rows("SELECT c.* FROM calls c JOIN positions p ON p.id = c.lot_id"
                           " WHERE p.kind = 'pass'"):
            events.append((c["entry_date"], 0, 100 * c["entry_credit"]))
        for e in self.rows("SELECT e.* FROM lot_exits e JOIN positions p ON p.id = e.position_id"
                           " WHERE p.kind = 'pass'"):
            events.append((e["exit_date"], 0, 100 * e["price"]))
        free = start
        for _, _, amount in sorted(events):
            free += amount
            self.assertGreaterEqual(free, -1e-6)

    def test_ladder_steps_are_spaced(self):
        seen = {}
        for p in self.rows("SELECT * FROM positions WHERE kind = 'pass' ORDER BY id"):
            alive = [q for q in seen.get(p["ticker"], []) if self.alive(q, p["entry_date"])]
            self.assertLess(len(alive), 3)
            if alive:
                self.assertLessEqual(p["entry_underlying"],
                                     min(q["entry_underlying"] for q in alive) * 0.95 + 1e-9)
            seen.setdefault(p["ticker"], []).append(p)

    def alive(self, p, day):
        if p["exit_date"] is None or p["exit_date"] > day:
            return True
        if p["exit_reason"] != "assigned":
            return False
        sold = self.rows(f"SELECT exit_date FROM lot_exits WHERE position_id = {int(p['id'])}")
        return not sold or sold[0][0] > day


if __name__ == "__main__":
    unittest.main()
