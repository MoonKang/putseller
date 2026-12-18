"""A stand-in for ib_async's IB object, answering from a synthetic world.

Lets `fetch` and `watch` run end to end without TWS. Needs ib_async installed
for its data classes.
"""
from __future__ import annotations

from datetime import date, datetime

import ib_async as api

from .market import BENCH, World, fridays, strike_step


class MockIB:
    def __init__(self, world: World, day: date, portfolio=()):
        self.world, self.day = world, day
        self.intraday: dict | None = None      # ticker -> tick dict for the current minute
        self.positions = list(portfolio)
        self.calls: list[str] = []
        self._ids: dict[int, object] = {}

    def __getattr__(self, name):
        if name.startswith(("placeOrder", "cancelOrder", "exercise")):
            raise AssertionError(f"the read-only feed called {name}")
        raise AttributeError(name)

    def connect(self, *a, readonly=False, **k):
        assert readonly, "the feed must connect read-only"
        self.calls.append("connect")

    def disconnect(self):
        self.calls.append("disconnect")

    def reqMarketDataType(self, kind):
        self.calls.append(f"market_data_type {kind}")

    def sleep(self, seconds):
        pass

    def qualifyContracts(self, *contracts):
        out = []
        for c in contracts:
            known = c.symbol in self.world.close or c.symbol == "VIX"
            if known and c.secType == "OPT":
                price = self._price(c.symbol)
                step = strike_step(price)
                known = abs(c.strike / step - round(c.strike / step)) < 1e-6
            if not known:
                out.append(None)
                continue
            c.conId = len(self._ids) + 1
            self._ids[c.conId] = c
            out.append(c)
        return out

    def _price(self, symbol):
        if self.intraday:
            if symbol == BENCH:
                return next(iter(self.intraday.values()))["market"]
            if symbol in self.intraday:
                return self.intraday[symbol]["price"]
        i = self.world.index(self.day)
        return self.world.vix[i] if symbol == "VIX" else self.world.close[symbol][i]

    @staticmethod
    def _ticker(contract, **values):
        t = api.Ticker(contract=contract)       # the constructor resets price fields
        for k, v in values.items():
            setattr(t, k, v)
        return t

    def reqTickers(self, contract):
        price = self._price(contract.symbol)
        return [self._ticker(contract, last=price, close=price)]

    def reqHistoricalData(self, contract, *a):
        i = self.world.index(self.day)
        series = self.world.vix if contract.symbol == "VIX" else self.world.close[contract.symbol]
        return [api.BarData(date=self.world.days[j], close=series[j])
                for j in range(max(0, i - 504), i)]

    def reqContractDetails(self, contract):
        return [api.ContractDetails(industry=self.world.stock(contract.symbol).sector)]

    def reqSecDefOptParams(self, symbol, exchange, sec_type, con_id):
        price = self._price(symbol)
        step = strike_step(price)
        strikes = [k * step for k in range(int(price * 0.5 / step), int(price * 1.3 / step))]
        expiries = [e.strftime("%Y%m%d") for e in fridays(self.day, 7, 120)]
        return [api.OptionChain("SMART", con_id, symbol, "100", expiries, strikes)]

    def reqMktData(self, contract, *a):
        expiry = datetime.strptime(contract.lastTradeDateOrContractMonth, "%Y%m%d").date()
        if self.intraday:
            q = next((p for p in self.intraday[contract.symbol]["puts"]
                      if p["expiry"] == expiry.isoformat() and p["strike"] == contract.strike), None)
        else:
            q = self.world.put(contract.symbol, self.day, expiry, contract.strike, contract.right)
        if q is None:
            return self._ticker(contract, bid=-1.0, ask=-1.0)
        greeks = api.OptionComputation(0, impliedVol=q["iv"], delta=q["delta"])
        return self._ticker(contract, bid=q["bid"], ask=q["ask"],
                            putOpenInterest=q["open_interest"],
                            callOpenInterest=q["open_interest"], modelGreeks=greeks)

    def cancelMktData(self, contract):
        pass

    def accountSummary(self):
        return [api.AccountValue("MOCK", tag, value, "USD", "") for tag, value in
                (("NetLiquidation", "500000"), ("TotalCashValue", "500000"))]

    def portfolio(self):
        return self.positions
