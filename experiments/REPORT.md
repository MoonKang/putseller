# Mock-data testing and experiments

All data is synthetic. These results test the code and show how rules behave
**under stated assumptions**. They are not evidence of what will make money.

Reproduce: `python3 -m putseller mock`, `python3 -m unittest discover -s tests`,
then `python3 experiments/run.py daily|study|intraday|report`.
Raw tables: `experiments/results/`. Hypotheses: `experiments/HYPOTHESES.md`.

## Bugs found and fixed

| bug | effect | fix |
|---|---|---|
| Assigned lots from `near_miss` (hypothetical) positions counted against real passes | on the golden path `assign_hold` made 10 trades instead of 33, `dip` 6 instead of 33 | count `pass` lots only (also in `watch` and `report`) |
| Drop detector measured from prices inside the "skipped" opening 15 minutes | alerts on opening noise | the reference price must be after the skip period |
| `replay` left out setups still unresolved at a data gap or the close | arm-versus-fire comparison dropped cases | listed as `unresolved` |
| Day measures recomputed for every contract | backtests about 3x slower | computed once per ticker |

Two intraday expectations were changed after seeing results: `late_spike` arms
(it is inside the window) but cannot fire; `slower_lower` fires, because a few
basis points of noise satisfy "no new low for 5 minutes" during a slow slide.

## Worlds

| world | built-in assumption |
|---|---|
| fair | implied vol = true vol, no skew, drift = risk-free rate |
| premium | implied vol 15% above expected, skew, volatility clustering, market stress spells |
| reversion | premium, plus each stock's own moves pull back toward their recent mean |
| knives | premium, plus company-specific slides that persist |

16 seeds per world, two years each, one contract per ticker. P&L includes
assigned shares marked at the end. `ret %/yr` is P&L per year of collateral
actually tied up; it ignores interest on cash.

## Hypotheses

| id | verdict | what happened |
|---|---|---|
| N0 | passed | fair world: held-to-expiry result minus fair value is 0 within error |
| H1 trend filter | partly | fewer trades. In `knives` lost $5.4k less, but return per collateral unchanged: it mostly reduced exposure. `reversion` cost not detectable |
| H2 dip | partly | `reversion`: return +6.3 ± 5.8 points (borderline). `knives`: smaller dollar loss, again mainly less exposure |
| H3 managed exits | supported | worst trade far smaller everywhere. Return lower in `premium` (-7.4 ± 6.9) and `reversion` (-6.6 ± 6.0), higher in `knives` (+11.0 ± 4.9) |
| H4 hold to expiry | mostly not | fewer trades, but P&L per trade unchanged. Return -2.5 ± 2.1 in `premium`, +2.6 ± 2.2 in `knives` |
| H5 low delta | weak | smaller dollar loss in `knives`; elsewhere not distinguishable |
| H6 no vol filters | inconclusive | more trades and exposure; return difference within noise |
| H7 no knife filter | weak | `knives`: $2.1k worse without it; return unchanged. It rarely binds |
| H8 unlimited lots | partly | much more collateral; in `knives` lost $7.1k more |
| H9 down day | inconclusive | fewer trades; per-trade difference within noise |
| I1 fire vs arm | misleading as stated | see below |
| I2 quiet days | passed, weak test | 0 of 200 Gaussian random-walk days armed; real intraday data has fatter tails |

## The two findings that matter

**1. The slowdown rule does not beat a timer.** Selling at "fire" beats selling
at "arm" in every session type, cascades included, because arming happens early,
while the drop is still under way. Against simply waiting 10 or 15 minutes after
arming, the rule adds nothing (all spikes, % of strike: fire -0.19, wait 10 min
-0.09, wait 15 min -0.18, wait 30 min -0.57). It also fires in 99% of cascades.
Requiring 20 quiet minutes cuts that to 48%, a lead to test on real recordings,
not a new default.

**2. Assignment makes results mostly stock exposure.** In `premium`, the base
rules win about 90% of trades, yet two-year P&L across seeds runs from -$30k to
+$60k and 6 of 16 are negative. Lots are never sold (no covered calls or exit
rule), so capital stays in them.

## Day measures (`study`)

Share of days ending below a one-sigma strike 26 sessions later:

| group | fair | premium | reversion | knives |
|---|---|---|---|---|
| all days | 15.4% | 16.2% | 14.6% | 27.4% |
| 52-week position under 25% | 16.6% | 16.9% | 13.1% | 29.3% |
| company-specific fall | 16.8% | 14.7% | 8.7% | 37.9% |
| day score 60+ | 15.9% | 18.2% | 14.1% | 25.2% |
| day score under 40 | 15.0% | 15.1% | 15.8% | 27.6% |

A company-specific fall is the safest entry in one world and the most dangerous
in another. Only real history can say which is closer. The day score is not
consistently helpful, so keep it as information rather than a gate.

## Limits

- Worlds were designed by the same author as the rules.
- No early assignment, dividends, holidays, commissions or slippage beyond the spread.
- The volatility surface is a simple formula; real skew and spreads move more in a panic.
- Daily runs decide on closing quotes.
- The IBKR path was exercised against `mockib.py`, not TWS.
