"""The second half of the wheel, and an optional paper cash account.

Assigned shares are a "lot" of 100. While a lot is held, one covered call at a
time is sold on it, at or above its cost basis. If the stock finishes above the
call strike the shares are sold there ("called away"), which frees the cash for
new puts.

With `[paper_account] track = true` the paper strategy also keeps a cash
balance, so the sizing rules limit it like a real account.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date

from .config import Rules
from .models import Holding, OpenPut, Snapshot

BUYBACKS = ("take_profit", "max_loss", "defend", "time_exit")


def held_lots(conn, ticker: str | None = None, kind: str | None = None) -> list:
    """Assigned lots not yet sold, joined with the put that created them."""
    sql = ("SELECT a.*, p.kind, p.blocked_by, p.strike AS put_strike, p.entry_credit,"
           " p.entry_underlying, p.entry_date FROM assignments a"
           " JOIN positions p ON p.id = a.position_id"
           " WHERE a.position_id NOT IN (SELECT position_id FROM lot_exits)")
    args = []
    if ticker:
        sql, args = sql + " AND a.ticker = ?", [*args, ticker]
    if kind:
        sql, args = sql + " AND p.kind = ?", [*args, kind]
    return conn.execute(sql + " ORDER BY a.position_id", args).fetchall()


def open_call(conn, lot_id: int):
    return conn.execute(
        "SELECT * FROM calls WHERE lot_id = ? AND exit_date IS NULL", (lot_id,)).fetchone()


def basis_of(conn, lot, cfg: dict) -> float:
    """Cost basis per share the call strike must respect."""
    basis = lot["cost_basis"]
    if cfg.get("lower_basis_by_call_premium"):
        (got,) = conn.execute("SELECT COALESCE(SUM(pnl), 0) FROM calls WHERE lot_id = ?",
                              (lot["position_id"],)).fetchone()
        basis -= got / 100
    return basis


def manage_calls(conn, snap: Snapshot, rules: Rules, result) -> None:
    """Mark, buy back or settle the open covered calls."""
    cfg = rules.raw.get("calls", {})
    today = snap.date
    rows = conn.execute(
        "SELECT c.*, a.ticker, p.kind FROM calls c JOIN assignments a ON a.position_id = c.lot_id"
        " JOIN positions p ON p.id = c.lot_id WHERE c.exit_date IS NULL ORDER BY c.id").fetchall()
    for c in rows:
        label = f"{c['ticker']} {c['expiry']} {c['strike']:g}C"
        t = snap.tickers.get(c["ticker"])
        if t is None:
            result.unmarked.append(label)
            continue
        expiry, credit = date.fromisoformat(c["expiry"]), c["entry_credit"]
        reason = cost = None
        if today >= expiry:
            cost = 0.0                      # any value in the money is given up through the shares
            reason = "called_away" if t.price > c["strike"] else "expired"
        else:
            q = t.find_call(expiry, c["strike"])
            if q is None or q.ask <= 0:
                result.unmarked.append(label)
                continue
            conn.execute("UPDATE calls SET last_ask = ? WHERE id = ?", (q.ask, c["id"]))
            tp = cfg.get("take_profit_pct")
            if tp is not None and q.ask <= credit * (1 - tp / 100):
                reason, cost = "take_profit", q.ask
        if reason is None:
            continue
        pnl = round((credit - cost) * 100, 2)
        conn.execute("UPDATE calls SET exit_date=?, exit_reason=?, exit_cost=?, pnl=? WHERE id=?",
                     (today.isoformat(), reason, cost, pnl, c["id"]))
        if reason == "called_away":
            conn.execute("INSERT INTO lot_exits VALUES (?, ?, ?, ?)",
                         (c["lot_id"], today.isoformat(), c["strike"], reason))
        result.call_exits.append({"position": label, "kind": c["kind"], "reason": reason, "pnl": pnl})


def pick_call(snap: Snapshot, t, basis: float, cfg: dict, rate: float):
    """The lowest qualifying strike at or above basis; among its expiries the best paying one."""
    floor = basis * (1 + cfg.get("min_over_basis_pct", 0) / 100)
    if not cfg.get("allow_in_the_money", False):
        floor = max(floor, t.price)
    good = []
    for q in t.calls:
        dte = (q.expiry - snap.date).days
        if not cfg["dte_min"] <= dte <= cfg["dte_max"] or q.strike < floor - 1e-9:
            continue
        if q.bid <= 0 or q.bid < cfg.get("min_bid", 0):
            continue
        if 100 * (q.ask - q.bid) / q.mid > cfg.get("max_spread_pct_of_mid", 100):
            continue
        annual = 100 * q.bid / t.price * 365 / dte
        if annual < cfg.get("min_annualized_return_pct", 0):
            continue
        if cfg.get("exclude_earnings_in_window") and (
                t.next_earnings is None or snap.date <= t.next_earnings <= q.expiry):
            continue
        good.append((q.strike, -annual, q.expiry, q))
    return min(good, key=lambda g: g[:3])[3] if good else None


def sell_calls(conn, snap: Snapshot, rules: Rules, result) -> None:
    cfg = rules.raw.get("calls", {})
    if not cfg.get("enabled"):
        return
    for lot in held_lots(conn):
        if open_call(conn, lot["position_id"]):
            continue
        t = snap.tickers.get(lot["ticker"])
        if t is None:
            continue
        basis = basis_of(conn, lot, cfg)
        q = pick_call(snap, t, basis, cfg, rules.risk_free_rate)
        label = f"{lot['ticker']} lot {lot['position_id']}"
        if q is None:
            if lot["kind"] == "pass":
                result.waiting.append(f"{label}: no call at or above {basis:.2f} pays enough")
            continue
        conn.execute(
            "INSERT INTO calls (lot_id, expiry, strike, entry_date, entry_credit,"
            " entry_underlying, basis, last_ask) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (lot["position_id"], q.expiry.isoformat(), q.strike, snap.date.isoformat(), q.bid,
             t.price, basis, q.ask))
        result.calls_opened.append({
            "position": f"{lot['ticker']} {q.expiry} {q.strike:g}C", "kind": lot["kind"],
            "credit": q.bid, "basis": basis})


# ---------------------------------------------------------------- paper account

def book(conn, starting_cash: float) -> dict:
    """Cash, open obligations and account value of the tracked paper account.

    Only `pass` positions count: near misses are hypothetical.
    """
    cash = starting_cash
    liability = 0.0
    puts = []
    for p in conn.execute("SELECT * FROM positions WHERE kind = 'pass'"):
        cash += p["entry_credit"] * 100
        if p["exit_reason"] in BUYBACKS:
            cash -= p["exit_cost"] * 100
        elif p["exit_reason"] == "assigned":
            cash -= p["strike"] * 100
        if p["exit_date"] is None:
            mark = conn.execute(
                "SELECT underlying, ask FROM marks WHERE position_id = ?"
                " ORDER BY mark_date DESC LIMIT 1", (p["id"],)).fetchone()
            ask = mark["ask"] if mark and mark["ask"] is not None else p["entry_credit"]
            liability += ask * 100
            puts.append((p, mark["underlying"] if mark else p["entry_underlying"]))
    for c in conn.execute("SELECT c.* FROM calls c JOIN positions p ON p.id = c.lot_id"
                          " WHERE p.kind = 'pass'"):
        cash += c["entry_credit"] * 100
        if c["exit_date"] is None:
            liability += c["last_ask"] * 100
        else:
            cash -= c["exit_cost"] * 100
    for (price,) in conn.execute("SELECT e.price FROM lot_exits e JOIN positions p"
                                 " ON p.id = e.position_id WHERE p.kind = 'pass'"):
        cash += price * 100
    lots = held_lots(conn, kind="pass")
    shares = sum(x["last_price"] * 100 for x in lots)
    collateral = sum(p["strike"] * 100 for p, _ in puts)
    equity = cash + shares - liability
    return {"cash": cash, "available": cash - collateral, "equity": equity, "shares": shares,
            "collateral": collateral, "puts": puts, "lots": lots}


def booked_snapshot(conn, snap: Snapshot, starting_cash: float) -> Snapshot:
    """The snapshot with the tracked paper account in place of the real one."""
    b = book(conn, starting_cash)

    def sector(ticker):
        t = snap.tickers.get(ticker)
        return t.sector if t else None

    return replace(
        snap, portfolio_value=b["equity"], cash=b["available"],
        holdings=tuple(Holding(x["ticker"], x["last_price"] * 100, sector(x["ticker"]))
                       for x in b["lots"]),
        open_puts=tuple(OpenPut(p["ticker"], p["strike"], date.fromisoformat(p["expiry"]), 1,
                                sector(p["ticker"]), price) for p, price in b["puts"]))
