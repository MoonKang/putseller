# Golden mock dataset

**Everything here is invented.** Fictional tickers; `SPY` and `VIX` are synthetic
series that only borrow the names. Regenerate with `python3 -m putseller mock`.
World `golden`, seed 7. Option mids are Black-Scholes (r = 4%) of
each quote's `iv`, to the cent.

| ticker | role |
|---|---|
| STDY | steady compounder |
| DIPR | quality name that dips and recovers |
| KNIF | company-specific collapse |
| CYCL | volatile cyclical |
| SHLD | holds up in selloffs |
| BNKA | bank |
| CLUB | thin-margin wide-moat retailer |
| THIN | illiquid options |

| scripted move | ticker | from | sessions | size |
|---|---|---|---|---|
| market selloff | SPY | 2026-04-06 | 15 | -13% |
| market recovery | SPY | 2026-05-04 | 40 | +12% |
| own dip | DIPR | 2026-07-06 | 12 | -18% |
| own recovery | DIPR | 2026-08-03 | 45 | +20% |
| collapse, first leg | KNIF | 2026-09-07 | 20 | -30% |
| collapse, second leg | KNIF | 2026-11-02 | 20 | -22% |
| second selloff | SPY | 2027-03-01 | 10 | -9% |

| snapshot | moment |
|---|---|
| 2026-03-16 | calm market before anything happens |
| 2026-04-24 | end of the market selloff |
| 2026-05-11 | early recovery |
| 2026-07-21 | DIPR has just finished its own dip |
| 2026-09-30 | KNIF after the first leg down |
| 2026-11-27 | KNIF after the second leg |

| intraday session | story | expected events |
|---|---|---|
| spike_then_base | fast drop, then a base; IV eases but stays rich | armed, fired |
| slower_lower | the user's case: price keeps sliding slowly, put gets cheaper | armed, fired |
| cascade | drop, ten quiet minutes, then a second leg | armed, fired |
| v_recovery | drop fully reverses within minutes | armed, dropped |
| slow_grind | same total fall spread over the whole day | none |
| quiet | nothing happens | none |
| drop_without_iv | price falls fast but options do not reprice | none |
| open_noise | spike in the first minutes after the open | none |
| late_spike | spike too near the close: noticed, never acted on | armed |
| wide_spread | good setup but the market stays too wide | armed, dropped |
| data_gap | feed drops out just after the spike | armed |
| market_wide | the index falls with the stock: skipped while the market is falling | armed, dropped |
