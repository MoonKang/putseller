"""Read-only Interactive Brokers feed, using the `ib_async` package.

Builds daily snapshots in the same JSON format /scan writes, and intraday ticks
for the watcher. Only data requests are made, on a read-only connection.
"""
from __future__ import annotations

import math
import sqlite3
import tomllib
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .. import intraday

NEW_YORK = ZoneInfo("America/New_York")


def load_config(path) -> dict:
    return tomllib.loads(Path(path).read_text())


def load_earnings(path, today: date) -> dict[str, str]:
    p = Path(path)
    if not p.exists():
        return {}
    return {k.upper(): v.isoformat() for k, v in tomllib.loads(p.read_text()).items()
            if v >= today}


def tracked(db_paths) -> dict:
    """What paper logs still need quoted.

    tickers: all to fetch. puts / calls: open contracts (ticker, expiry, strike).
    lots: ticker -> lowest cost basis among held shares, which need a call chain.
    """
    out = {"tickers": set(), "puts": set(), "calls": set(), "lots": {}}
    for path in db_paths:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
            for t, e, k in conn.execute(
                    "SELECT ticker, expiry, strike FROM positions WHERE settled_date IS NULL"):
                out["tickers"].add(t)
                out["puts"].add((t, date.fromisoformat(e), float(k)))
            if "assignments" in have:
                sold = (" WHERE position_id NOT IN (SELECT position_id FROM lot_exits)"
                        if "lot_exits" in have else "")
                for t, basis in conn.execute(
                        "SELECT ticker, cost_basis FROM assignments" + sold):
                    out["tickers"].add(t)
                    out["lots"][t] = min(basis, out["lots"].get(t, basis))
            if "calls" in have:
                for t, e, k in conn.execute(
                        "SELECT a.ticker, c.expiry, c.strike FROM calls c JOIN assignments a"
                        " ON a.position_id = c.lot_id WHERE c.exit_date IS NULL"):
                    out["calls"].add((t, date.fromisoformat(e), float(k)))
        finally:
            conn.close()
    return out


def _ok(x) -> float | None:
    """IB reports missing numbers as NaN, None or -1."""
    return None if x is None or math.isnan(x) or x < 0 else float(x)


class Feed:
    def __init__(self, cfg: dict, ib=None, api=None, now=None):
        if api is None:
            try:
                import ib_async as api
            except ImportError as err:
                raise SystemExit("the IBKR feed needs ib_async: pip install ib_async") from err
        self.api, self.cfg = api, cfg
        self.now = now or (lambda: datetime.now(NEW_YORK))
        self.ib = ib or api.IB()
        self.warnings: list[str] = []
        self._stocks, self._chains = {}, {}

    def connect(self) -> None:
        self.ib.connect(self.cfg["host"], self.cfg["port"], clientId=self.cfg["client_id"],
                        readonly=True)
        self.ib.reqMarketDataType(self.cfg["market_data_type"])

    def close(self) -> None:
        self.ib.disconnect()

    def stock(self, symbol: str):
        if symbol not in self._stocks:
            # IB writes share classes with a space: BRK.B is "BRK B".
            c = self.api.Stock(symbol.replace(".", " "), "SMART", "USD")
            found = self.ib.qualifyContracts(c)
            if not found or found[0] is None:
                raise ValueError(f"IBKR does not recognise {symbol}")
            self._stocks[symbol] = found[0]
        return self._stocks[symbol]

    def price(self, contract) -> float:
        (t,) = self.ib.reqTickers(contract)
        for value in (t.marketPrice(), t.close):
            if _ok(value):
                return float(value)
        raise ValueError(f"no price for {contract.symbol}")

    def daily(self, contract) -> list[list]:
        bars = self.ib.reqHistoricalData(
            contract, "", self.cfg["history"], "1 day", "TRADES", True)
        if not bars:
            self.warnings.append(f"{contract.symbol}: no daily history")
        return [[b.date.isoformat()[:10], b.close] for b in bars]

    def sector(self, contract) -> str | None:
        details = self.ib.reqContractDetails(contract)
        return (details[0].industry or None) if details else None

    def chain(self, symbol: str, price: float, dte_min: int, dte_max: int,
              right: str = "P", strikes_between: tuple[float, float] | None = None) -> list:
        """Option contracts inside the expiry and strike window (default: puts)."""
        stock = self.stock(symbol)
        if symbol not in self._chains:
            params = self.ib.reqSecDefOptParams(stock.symbol, "", "STK", stock.conId)
            smart = [p for p in params
                     if p.exchange == "SMART" and p.tradingClass == stock.symbol.replace(" ", "")]
            if not smart:
                raise ValueError(f"{symbol}: no SMART option chain")
            self._chains[symbol] = smart[0]
        chain = self._chains[symbol]
        today = self.now().date()
        expiries = [e for e in sorted(chain.expirations)
                    if dte_min <= (datetime.strptime(e, "%Y%m%d").date() - today).days <= dte_max]
        low, high = strikes_between or (self.cfg["strike_low"] * price,
                                        self.cfg["strike_high"] * price)
        strikes = [k for k in sorted(chain.strikes) if low <= k <= high]
        return self.qualify([self.api.Option(stock.symbol, e, k, right, "SMART")
                             for e in expiries for k in strikes])

    def qualify(self, contracts: list) -> list:
        if not contracts:
            return []
        # Not every strike exists for every expiry; unknown ones come back as None.
        return [c for c in self.ib.qualifyContracts(*contracts) if c is not None and c.conId]

    def quotes(self, contracts: list) -> list[dict]:
        out = []
        size = self.cfg["batch"]
        for i in range(0, len(contracts), size):
            batch = contracts[i:i + size]
            # Generic tick 101 asks for option open interest.
            tickers = [self.ib.reqMktData(c, "101", False, False) for c in batch]
            self.ib.sleep(self.cfg["quote_wait_seconds"])
            for c, t in zip(batch, tickers):
                bid, ask = _ok(t.bid), _ok(t.ask)
                if bid is not None and ask is not None and ask > 0:
                    g = t.modelGreeks
                    oi = _ok(t.callOpenInterest if c.right == "C" else t.putOpenInterest)
                    out.append({
                        "symbol": c.symbol,
                        "expiry": datetime.strptime(
                            c.lastTradeDateOrContractMonth, "%Y%m%d").date().isoformat(),
                        "strike": float(c.strike), "bid": bid, "ask": ask,
                        "open_interest": None if oi is None else int(oi),
                        "iv": _ok(g.impliedVol) if g else None,
                        "delta": None if not g or g.delta is None or math.isnan(g.delta)
                        else g.delta,
                    })
                self.ib.cancelMktData(c)
        if len(out) < len(contracts):
            self.warnings.append(f"{len(contracts) - len(out)} contracts had no two-sided quote")
        return out

    def account(self) -> tuple[dict, list, list]:
        values = {v.tag: v.value for v in self.ib.accountSummary() if v.currency in ("USD", "")}
        try:
            account = {"portfolio_value": float(values["NetLiquidation"]),
                       "cash": float(values["TotalCashValue"])}
        except KeyError as err:
            raise ValueError(f"IBKR account summary has no {err}") from err
        holdings, puts = [], []
        for item in self.ib.portfolio():
            c = item.contract
            if c.secType == "STK" and item.position:
                holdings.append({"ticker": c.symbol, "market_value": item.marketValue})
            elif c.secType == "OPT" and c.right in ("P", "PUT") and item.position < 0:
                puts.append({
                    "ticker": c.symbol, "strike": c.strike,
                    "expiry": datetime.strptime(
                        c.lastTradeDateOrContractMonth[:8], "%Y%m%d").date().isoformat(),
                    "contracts": int(-item.position),
                })
        return account, holdings, puts

    def _named(self, symbol: str, stock, contracts: list, wanted, right: str) -> list:
        """Add specific open contracts that the window missed."""
        have = {(c.lastTradeDateOrContractMonth[:8], float(c.strike)) for c in contracts}
        return contracts + self.qualify([
            self.api.Option(stock.symbol, e.strftime("%Y%m%d"), k, right, "SMART")
            for t, e, k in sorted(wanted)
            if t == symbol and e >= self.now().date() and (e.strftime("%Y%m%d"), k) not in have])

    def snapshot(self, universe: list[str], extra_tickers=(), extra_contracts=(),
                 earnings: dict | None = None, lots: dict | None = None,
                 call_contracts=()) -> dict:
        lots = lots or {}
        cfg, earnings = self.cfg, earnings or {}
        account, holdings, open_puts = self.account()
        tickers = []
        names = sorted(set(universe) | set(extra_tickers))
        for name in names + sorted({h["ticker"] for h in holdings} - set(names)):
            held_only = name not in names
            try:
                stock = self.stock(name)
                sector = self.sector(stock)
                for h in holdings:
                    if h["ticker"] == name:
                        h["sector"] = sector
                if held_only:
                    continue
                price = self.price(stock)
                contracts = (self.chain(name, price, cfg["dte_min"], cfg["dte_max"])
                             if name in universe else [])
                contracts = self._named(name, stock, contracts, extra_contracts, "P")
                calls = []
                if name in lots:
                    # Calls from around the cost basis (or the price, if higher) upward.
                    floor = max(lots[name], price)
                    calls = self.chain(name, price, cfg["dte_min"], cfg["dte_max"], "C",
                                       (min(lots[name], price) * 0.99, floor * 1.15))
                calls = self._named(name, stock, calls, call_contracts, "C")
                tickers.append({
                    "ticker": name, "sector": sector, "price": price,
                    "next_earnings": earnings.get(name), "iv_rank": None,
                    "daily": self.daily(stock), "puts": self.quotes(contracts),
                    "calls": self.quotes(calls),
                })
            except ValueError as err:
                if held_only:
                    self.warnings.append(str(err))
                    continue
                raise
        bench = self.stock(cfg["benchmark"])
        market = {"benchmark": {"ticker": cfg["benchmark"], "price": self.price(bench),
                                "daily": self.daily(bench)}}
        try:
            (vix,) = self.ib.qualifyContracts(self.api.Index("VIX", "CBOE", "USD"))
            market["vix"] = self.price(vix)
            market["vix_closes_1y"] = [c for _, c in self.daily(vix)][-252:]
        except (ValueError, AttributeError) as err:
            self.warnings.append(f"VIX unavailable: {err}")
        return {"taken_at": self.now().isoformat(timespec="seconds"), "source": "ibkr",
                "account": account, "holdings": holdings, "open_puts": open_puts,
                "market": market, "tickers": tickers}

    def watch_list(self, tickers: list[str], dte_min: int, dte_max: int) -> dict[str, list]:
        """A fixed set of puts per ticker, chosen once, so quotes are comparable all day."""
        out = {}
        for name in tickers:
            price = self.price(self.stock(name))
            puts = self.chain(name, price, dte_min, dte_max)
            if puts:
                first = min(c.lastTradeDateOrContractMonth for c in puts)
                near = sorted((c for c in puts if c.lastTradeDateOrContractMonth == first),
                              key=lambda c: -c.strike)
                # Spread the strikes from just below the money down to about 15% under it,
                # so a roughly 0.25-delta put is covered whatever the strike spacing.
                band = [c for c in near if 0.85 * price <= c.strike <= price]
                n = self.cfg["watch_strikes"]
                if len(band) > n:
                    band = [band[round(i * (len(band) - 1) / (n - 1))] for i in range(n)]
                out[name] = band
        return out

    def ticks(self, watch: dict[str, list]) -> list[intraday.Tick]:
        """One poll of every watched stock, the benchmark and their puts."""
        bench = self.price(self.stock(self.cfg["benchmark"]))
        flat = [c for cs in watch.values() for c in cs]
        quotes = self.quotes(flat)
        prices = {n: self.price(self.stock(n)) for n in watch}
        stamp = self.now().replace(microsecond=0)
        out = []
        for name in watch:
            symbol = self.stock(name).symbol
            out.append(intraday.parse_tick({
                "t": stamp.isoformat(), "ticker": name, "price": prices[name], "market": bench,
                "puts": [q for q in quotes if q["symbol"] == symbol]}))
        return out
