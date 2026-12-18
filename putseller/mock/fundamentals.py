"""Invented scanner rows for the stock screen, including the awkward cases.

EXPECTED states, for each row, which screen.toml criteria it should fail.
"""
from __future__ import annotations

from .market import STOCKS

FIELDS = ("Last", "Market cap", "Beta", "Return on equity", "Net profit margin", "LT debt/cap",
          "FCF/share", "Opt OI", "Implied volatility", "IV rank", "Historical volatility",
          "Forward P/E", "Rev growth")

#        price  cap   beta  roe   margin debt  fcf    optOI    iv    ivr  rv    fpe  growth
ROWS = {
    "STDY": (62, 210e9, .55, .32, .19, .38, 2.9, 600000, .18, .40, .16, 22, .05),
    "DIPR": (150, 480e9, 1.15, .41, .27, .25, 6.8, 1500000, .31, .55, .29, 24, .14),
    "KNIF": (95, 80e9, 1.00, .18, .11, .44, 3.1, 400000, .33, .60, .31, 15, .02),
    "CYCL": (110, 130e9, 1.30, .19, .14, .30, 7.9, 900000, .39, .52, .37, 11, .10),
    "SHLD": (180, 320e9, .45, .28, .22, .33, 7.2, 500000, .20, .45, .17, 19, .07),
    "BNKA": (120, 290e9, 1.10, .16, .29, .50, -9.5, 800000, .24, .42, .22, 12, .06),
    "CLUB": (210, 350e9, .80, .29, .029, .18, 5.4, 450000, .21, .50, .19, 38, .09),
    "THIN": (48, 60e9, .50, .11, .13, .57, 1.0, 40000, .19, .30, .17, 17, .01),
    # screen-only edge cases
    "LOSS": (35, 70e9, 1.20, -.08, -.12, .40, -1.2, 300000, .55, .70, .50, -9, .30),
    "DEBT": (88, 90e9, .90, .35, .12, .82, 4.0, 250000, .27, .40, .25, 14, .03),
    "HYPE": (320, 900e9, 2.10, .55, .40, .10, 5.0, 4000000, .65, .80, .60, 60, .90),
    "BIGP": (1450, 700e9, .90, .45, .30, .20, 40.0, 300000, .28, .50, .26, 30, .12),
    "SMAL": (40, 12e9, 1.00, .20, .15, .20, 2.0, 150000, .35, .40, .33, 16, .08),
    "GAPS": (75, 100e9, None, .22, .18, .30, 3.5, 200000, .26, .45, .24, 18, .07),
    "RICH": (140, 200e9, 1.10, .30, .25, .20, 1.0, 700000, .42, .75, .40, 80, .35),
    "TWNA": (130, 500e9, 1.05, .33, .28, .12, 5.5, 900000, .28, .50, .26, 20, .15),
    "TWNC": (129, 500e9, 1.05, .33, .28, .12, 5.5, 700000, .29, .50, .26, 20, .15),
}
SECTORS = {**{s.ticker: s.sector for s in STOCKS}, "LOSS": "Technology", "DEBT": "Industrials",
           "HYPE": "Technology", "BIGP": "Healthcare", "SMAL": "Industrials",
           "GAPS": "Energy", "RICH": "Technology", "TWNA": "Communication Services",
           "TWNC": "Communication Services"}
NAMES = {"TWNA": "Twin Media Class A", "TWNC": "Twin Media Class C"}

EXPECTED = {
    "STDY": [], "DIPR": [], "KNIF": [], "CYCL": [], "SHLD": [], "BNKA": [], "CLUB": [],
    "THIN": ["option_open_interest"],
    "LOSS": ["net_margin", "roe", "fcf_per_share", "fcf_yield", "forward_pe"],
    "DEBT": ["lt_debt_to_capital"], "HYPE": ["beta", "forward_pe"], "BIGP": ["price"],
    "SMAL": ["market_cap"], "GAPS": ["beta"], "RICH": ["forward_pe"], "TWNA": [], "TWNC": [],
}
MOAT = {"CLUB": "invented membership moat (mock data)"}


def scan_json(prices: dict[str, float] | None = None) -> dict:
    """`prices` replaces the listed price (and rescales cap, FCF and P/E around it)."""
    results = []
    for ticker, values in ROWS.items():
        if prices and ticker in prices:
            k = prices[ticker] / values[0]
            price, cap, beta, roe, margin, debt, fcf, oi, iv, ivr, rv, fpe, growth = values
            # Cash flow per share grew with the price, so yield and multiples stay as designed.
            values = (round(prices[ticker], 2), cap * k, beta, roe, margin, debt,
                      round(fcf * k, 3), oi, iv, ivr, rv, fpe, growth)
        cols = {f: "" if v is None else str(v) for f, v in zip(FIELDS, values)}
        cols.update(Name=NAMES.get(ticker, f"{ticker} Mock Corp"), Sector=SECTORS[ticker],
                    Symbol=ticker)
        results.append({"ticker": ticker, "columns": cols})
    return {"data": {"result": {"total_items": len(results), "results": results}}}
