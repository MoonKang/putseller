"""Replay the paper engine over a synthetic world, day by day.

Uses exactly the same `paper.run` as live scans. Results are only as meaningful
as the world's assumptions (see mock/market.py).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date

from . import paper, store, wheel
from .config import Rules
from .mock import market
from .models import parse_snapshot


@dataclass
class Result:
    trades: int = 0
    win_rate: float | None = None
    assigned: int = 0
    premium: float = 0.0
    pnl: float = 0.0                # economic: closed options, open marks, assigned shares
    return_pct: float | None = None # pnl per year on the collateral actually tied up
    worst: float | None = None      # worst single trade
    avg_collateral: float = 0.0
    take_profits: int = 0
    calls_sold: int = 0
    called_away: int = 0
    still_held: int = 0
    # Tracked accounts only:
    account_return_pct: float | None = None   # per year, on the whole account
    max_drawdown_pct: float | None = None     # worst fall from a previous high
    invested_pct: float | None = None         # average share of the account in use


def run(world: market.World, rules: Rules, start: date = market.SIM_START,
        end: date = market.SIM_END, conn=None):
    """Returns (connection holding the full log, last day)."""
    conn = conn or store.connect(":memory:")
    rules = replace(rules, raw={**rules.raw, "universe": [s.ticker for s in world.stocks]})
    entry = rules["entry"]
    dte = (entry["dte_min"], entry["dte_max"])
    day = None
    for day in world.sim_days(start, end):
        needed = [(r["ticker"], date.fromisoformat(r["expiry"]), r["strike"]) for r in conn.execute(
            "SELECT ticker, expiry, strike FROM positions WHERE settled_date IS NULL")]
        held = wheel.held_lots(conn)
        lots: dict[str, float] = {}
        for x in held:
            lots[x["ticker"]] = min(x["cost_basis"], lots.get(x["ticker"], x["cost_basis"]))
        if not rules.raw.get("calls", {}).get("enabled"):
            lots = {}
        open_calls = [(r["ticker"], date.fromisoformat(r["expiry"]), r["strike"]) for r in
                      conn.execute("SELECT a.ticker, c.expiry, c.strike FROM calls c JOIN"
                                   " assignments a ON a.position_id = c.lot_id"
                                   " WHERE c.exit_date IS NULL")]
        # Only the entry window plus held contracts, and strikes up to the money: keeps it fast.
        snap = parse_snapshot(world.snapshot(day, dte=dte, strikes=(0.75, 1.0), contracts=needed,
                                             lots=lots, call_contracts=open_calls))
        paper.run(conn, snap, rules)
    return conn, day


def trades(conn, world: market.World, last: date, kind: str = "pass") -> list[dict]:
    """One row per paper position with its economic result as of `last`."""
    out = []
    shares = {r["position_id"] for r in conn.execute("SELECT position_id FROM assignments")}
    for p in conn.execute("SELECT * FROM positions WHERE kind = ? ORDER BY id", (kind,)):
        entered = date.fromisoformat(p["entry_date"])
        exited = date.fromisoformat(p["exit_date"]) if p["exit_date"] else last
        collateral_days = p["strike"] * 100 * (exited - entered).days
        if p["id"] in shares:
            # The whole wheel cycle: shares (sold or marked) against basis, plus every call.
            basis = p["strike"] - p["entry_credit"]
            sale = conn.execute("SELECT exit_date, price FROM lot_exits WHERE position_id = ?",
                                (p["id"],)).fetchone()
            end = date.fromisoformat(sale["exit_date"]) if sale else last
            price = sale["price"] if sale else world.close[p["ticker"]][world.index(last)]
            (calls,) = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN exit_date IS NULL THEN (entry_credit - last_ask)"
                " * 100 ELSE pnl END), 0) FROM calls WHERE lot_id = ?", (p["id"],)).fetchone()
            pnl = (price - basis) * 100 + calls
            collateral_days = p["strike"] * 100 * (end - entered).days
        elif p["exit_date"]:
            pnl = p["exit_pnl"]
        else:
            mark = conn.execute(
                "SELECT ask FROM marks WHERE position_id = ? AND ask IS NOT NULL"
                " ORDER BY mark_date DESC LIMIT 1", (p["id"],)).fetchone()
            pnl = 0.0 if mark is None else (p["entry_credit"] - mark["ask"]) * 100
        out.append({"ticker": p["ticker"], "entered": entered, "strike": p["strike"],
                    "credit": p["entry_credit"], "reason": p["exit_reason"], "pnl": pnl,
                    "assigned": p["id"] in shares, "collateral_days": collateral_days})
    return out


def summarize(conn, world: market.World, last: date, start: date = market.SIM_START) -> Result:
    rows = trades(conn, world, last)
    account = _account(conn)
    if not rows:
        return Result(**account)
    days = sum(r["collateral_days"] for r in rows)
    pnl = sum(r["pnl"] for r in rows)
    return Result(
        trades=len(rows), win_rate=sum(r["pnl"] > 0 for r in rows) / len(rows),
        assigned=sum(r["assigned"] for r in rows),
        premium=sum(r["credit"] * 100 for r in rows), pnl=pnl,
        return_pct=None if not days else 100 * pnl / days * 365,
        worst=min(r["pnl"] for r in rows),
        avg_collateral=days / max((last - start).days, 1),
        take_profits=sum(r["reason"] == "take_profit" for r in rows),
        calls_sold=conn.execute("SELECT COUNT(*) FROM calls c JOIN positions p ON p.id = c.lot_id"
                                " WHERE p.kind = 'pass'").fetchone()[0],
        called_away=conn.execute("SELECT COUNT(*) FROM lot_exits e JOIN positions p"
                                 " ON p.id = e.position_id WHERE p.kind = 'pass'").fetchone()[0],
        still_held=len(wheel.held_lots(conn, kind="pass")),
        **account,
    )


def drawdown_pct(values: list[float]) -> float:
    peak, worst = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return 100 * worst


def _account(conn) -> dict:
    rows = conn.execute("SELECT day, value, invested FROM equity ORDER BY scan_id").fetchall()
    if len(rows) < 2:
        return {}
    start = conn.execute("SELECT rules_json FROM scans ORDER BY id LIMIT 1").fetchone()[0]
    start = float(json.loads(start)["paper_account"]["cash"])
    years = (date.fromisoformat(rows[-1]["day"]) - date.fromisoformat(rows[0]["day"])).days / 365
    return {
        "account_return_pct": 100 * ((rows[-1]["value"] / start) ** (1 / years) - 1),
        "max_drawdown_pct": drawdown_pct([start, *(r["value"] for r in rows)]),
        "invested_pct": 100 * sum(r["invested"] / r["value"] for r in rows) / len(rows),
    }


def buy_and_hold_pct(world: market.World, last: date, start: date = market.SIM_START) -> float:
    """Annualized simple return of holding every stock equally over the same span."""
    first = next(d for d in world.days if d >= start)
    a, b = world.index(first), world.index(last)
    total = sum(world.close[s.ticker][b] / world.close[s.ticker][a] - 1 for s in world.stocks)
    return 100 * total / len(world.stocks) / ((last - first).days / 365)
