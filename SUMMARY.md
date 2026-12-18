# Where the put/call wheel stands

**All market data here is invented.** The numbers show how the rules behave in
markets we designed. They do not forecast returns.

## 1. What exists

| stage | what it does | state |
|---|---|---|
| Pick stocks | size, profit, debt, cash flow, valuation; ranked by quality and value | works on scanner data; moat is only hand-written exceptions |
| Pick the day | 52-week position, return vs SPY, filters, 0-100 score | works; score not shown to be useful |
| Pick the moment | arms on a sharp drop with an IV jump, fires when it slows; market brake | prototype; not better than a timer |
| Sell puts | 30-45 days, delta 0.15-0.30, liquidity, earnings and sizing rules | paper only |
| Assignment | keep the shares | paper only |
| Sell calls | lowest strike at or above cost basis, never below the price | new |
| Live data | Robinhood `/scan` (daily); IBKR `fetch` / `watch` | IBKR only tested against a fake |
| Testing | golden dataset, simulated worlds, automated tests | synthetic |

No code can place an order.

## 2. Words used in the results

| term | meaning |
|---|---|
| return/yr | change in the whole $500k account per year. Idle cash earns nothing here |
| worst fall | biggest drop of the account from an earlier high (max drawdown) |
| in use | average share of the account held as shares or set aside for puts |
| puts / calls | contracts sold |
| sold (called away) | assigned lots that left through a call |
| stuck | lots still held when the test ended |
| seed | one random version of a market. Results are averages over 10 |
| `+0.5 ± 0.3 *` | this strategy made 0.5 points a year more than the plain wheel; luck plausibly moves that by 0.3 either way. `*` means the whole range is on one side of zero. Without `*`, treat it as no proven difference |

Terms from the previous round:

| term | meaning |
|---|---|
| win | share of trades that made money. 90% wins can still lose money when the 10% are large |
| assigned | puts that ended with us buying the shares |
| P&L vs base | dollars more or less than the default rules, same random markets |
| ret %/yr (old tables) | profit per year divided only by the money actually tied up, not the whole account |
| worst $ | the single worst trade |
| avg coll | average money tied up |
| fair-value check | when options are priced exactly right, selling them should earn nothing beyond costs. It did, which is evidence the bookkeeping is right |
| % of strike | profit per share divided by the strike: 1% on a $200 put is $2 a share, $200 a contract |
| arm / fire | arm = "a sharp drop is happening"; fire = "it has slowed, sell now" |
| timer control | ignore the fire rule and sell N minutes after arm. A rule has to beat this to be worth having |
| ended below strike | how often the stock finished 26 sessions later under a strike set one typical move below |

## 3. Did covered calls let us sell more puts?

Yes, in every market except the slow bear (5 and 5). Without a cash limit, as in
the previous round (average puts per run, and total dollars per one-contract book):

| market | puts: no calls -> wheel | P&L: no calls -> wheel |
|---|---|---|
| rising | 32 -> 39 | +9,483 -> +7,580 |
| sideways | 24 -> 32 | +1,486 -> +2,127 |
| crash, rebounds | 24 -> 35 | +3,474 -> +3,265 |
| crash, stays down | 16 -> 21 | -7,212 -> -4,808 |
| slow bear | 5 -> 5 | -820 -> -709 |
| one stock collapses | 24 -> 29 | +950 -> -1,499 |
| one stock dips, recovers | 28 -> 36 | +5,379 -> +3,685 |
| random: fair | 29 -> 56 | +3,776 -> +2,912 |
| random: premium | 33 -> 50 | +6,154 -> +1,161 |
| random: reversion | 37 -> 51 | +3,632 -> +5,406 |
| random: knives | 19 -> 27 | -19,703 -> -14,653 |

More trades did not reliably mean more money. Calls give up the rebound. On the
$500k account the wheel's worst fall was smaller than or equal to puts-only in
every market, while differences in return were mostly within luck.

**Shares far under cost basis earn almost nothing.** Share of held days with a
call open (3 seeds):

| stock vs cost basis | premium | knives |
|---|---|---|
| within 5% below, or above | 97% | 97% |
| 5-15% below | 65% | 69% |
| more than 15% below | 29% | 13% |

## 4. Market by market (plain wheel, $500k account)

| market | what stocks did (average stock) | buy and hold: return/yr, worst fall | wheel: return/yr, worst fall, in use | what it means for us |
|---|---|---|---|---|
| rising | +19%, worst fall 18% | 19.6%, -9.5% | 1.5%, -1.0%, 9% | we miss most of the rise: premium is capped and calls sell the winners |
| sideways | +2%, worst fall 24% | 1.7%, -16.4% | 0.4%, -0.8%, 7% | far calmer, but less money made on the account as a whole |
| crash then rebound | +6%, worst fall 24% | 6.1%, -20.0% | 0.7%, -1.6%, 10% | small damage, small share of the rebound |
| crash, stays down | -20%, worst fall 34% | -20.0%, -28.3% | -1.0%, -2.3%, 8% | loses, mainly less because little is invested |
| slow bear | -25%, worst fall 28% | -24.8%, -26.5% | -0.1%, -0.3%, 1% | filters almost stop trading |
| one stock collapses (-43%) | +4%, worst fall 26% | 3.8%, -15.5% | -0.3%, -1.9%, 10% | the wheel lost about $1,700 on that stock |
| one stock dips 31% and recovers | +11%, worst fall 22% | 10.8%, -13.3% | 0.8%, -1.2%, 9% | calls gave up part of the recovery (that stock: +$978 without calls, +$302 with) |
| random: fair | +5%, worst fall 29% | 2.0%, -19.5% | 0.3%, -1.7%, 8% | no built-in edge |
| random: premium (options 15% rich) | +5%, worst fall 34% | 1.9%, -25.8% | 0.1%, -3.0%, 8% | rich options alone did not show up clearly above luck |
| random: reversion | +6%, worst fall 28% | 2.4%, -21.5% | 0.5%, -2.1%, 8% | friendliest to the idea of buying dips |
| random: knives | -41%, worst fall 57% | -23.8%, -47.6% | -1.5%, -3.7%, 6% | the danger case |

The one-year rows are scripted situations with options 15% rich. The random rows
are two years. Buy and hold is 100% invested; the wheel is about 90% in cash, so
compare the two with that in mind. Interest on that cash (not modelled) would add
a few points a year at a 4% rate.

Why so much cash: one contract per stock, eight stocks, and filters. In one
`premium` year the rules that most often rejected a candidate put were earnings
inside the window (49%), return under 12% a year (46%), VIX rank (44%) and IV
rank (36%). One candidate can fail several.

## 5. Hybrid and dynamic strategies (change vs plain wheel, points per year)

| market | ladder | dynamic | pause in falls | lone dips only | fewer IV/VIX filters |
|---|---|---|---|---|---|
| rising | +0.5 ± 0.3 * | +0.5 ± 0.3 * | -0.0 ± 0.0 | -0.7 ± 0.5 * | +1.1 ± 0.8 * |
| sideways | +0.1 ± 0.2 | +0.2 ± 0.2 * | -0.0 ± 0.1 | -0.3 ± 0.4 | +0.2 ± 0.5 |
| crash_rebound | +0.3 ± 0.4 | +0.3 ± 0.4 | -0.0 ± 0.0 | -0.3 ± 0.5 | +0.2 ± 0.3 |
| crash_stays | -0.1 ± 0.7 | -0.1 ± 0.7 | -0.0 ± 0.1 | +0.7 ± 0.5 * | -1.0 ± 0.7 * |
| slow_bear | -0.0 ± 0.0 | -0.0 ± 0.0 | -0.0 ± 0.0 | +0.1 ± 0.3 | -1.1 ± 0.5 * |
| one_collapses | -0.1 ± 1.0 | -0.1 ± 1.0 | -0.0 ± 0.1 | +0.3 ± 0.8 | +0.4 ± 0.8 |
| one_dips_back | +0.3 ± 0.3 | +0.3 ± 0.3 | +0.0 ± 0.0 | -0.4 ± 0.5 | +0.1 ± 0.7 |
| fair | +0.2 ± 0.4 | +0.2 ± 0.4 | -0.0 ± 0.0 | +0.0 ± 0.3 | +0.0 ± 0.3 |
| premium | -0.0 ± 0.5 | -0.0 ± 0.4 | +0.1 ± 0.2 | -0.2 ± 0.4 | +0.4 ± 0.8 |
| reversion | +0.2 ± 0.4 | +0.2 ± 0.4 | -0.0 ± 0.1 | -0.3 ± 0.5 | +0.7 ± 0.7 * |
| knives | -1.5 ± 0.9 * | -1.4 ± 0.9 * | +0.0 ± 0.3 | +0.2 ± 0.5 | -0.7 ± 0.6 * |

About 55 comparisons are shown, so a few `*` will be luck. Full tables:
`experiments/results/wheel.txt`.

- **Ladder** (up to 3 puts per stock, each after another 5% fall; per-stock cap
  raised to 20%): more puts and more money in use. Slightly better when rising,
  clearly worse in `knives` (-1.5 a year, worst fall -7.1% vs -3.7%). In the
  single collapse, that stock lost about $2,800 against $1,700.
- **Dynamic** (ladder, one new put a day while SPY falls): nearly the same as the ladder.
  The daily limit did not bind in the run I inspected, where no day ever opened
  more than one put anyway. A real brake would have to limit puts per week or
  total money added during a fall.
- **Pause** (no new puts while SPY falls): hardly differs. In two inspected years
  only 1 of 22 and 2 of 18 puts were opened on falling days to begin with.
- **Lone dips** (only after a 1-sigma down day, market not falling, company-specific
  falls allowed): about half the trades and smaller falls. Better when a crash
  stays down, worse when rising. It changes three things at once.
- **Fewer filters** (no IV rank, IV/realized or VIX rules): more puts. Better in
  `rising` and `reversion`, worse in `crash_stays`, `slow_bear` and `knives`.
- **Calls 5% above basis**: no clear difference from at-basis anywhere.

## 6. Your idea: market-wide fall vs one stock falling

Daily view, how often a stock ended below the test strike after a sharp down day:

| market | market also down | market healthy |
|---|---|---|
| fair | 17.3% | 20.4% |
| premium | 18.9% | 21.8% |
| reversion | 18.7% | 12.7% |
| knives | 34.6% | 30.4% |

Your expectation (a lone drop is safer) holds in two markets and reverses in two.
These markets do not contain real news, so this cannot settle it. `study` now
prints these two rows for any snapshot, including real history.

Intraday, average P&L to the close (% of stock price) when the whole market falls,
with the four drop types equally likely:

| policy | average | second leg down | drop stops |
|---|---|---|---|
| sell as usual | -0.18 | -2.76 | +0.75 |
| wait for 20 quiet minutes | +0.10 | -0.72 | +0.48 |
| skip (current default, as you suggested) | +0.03 | -0.01 | 0.00 |

Waiting did best here, mainly by avoiding second legs. The simulation gives lone
and market-wide drops the same mix of aftermaths, so it cannot say which is more
likely to continue. What it does say: with the normal fire rule, selling into a
drop breaks even if about 1 in 5 have a second big leg. More than that, and
selling loses.

## 7. What I would do

1. Run the plain wheel on paper. Hold off on the ladder until real data shows
   falls tend to reverse.
2. Put a hard cap on money per stock. The collapse case is where the damage is.
3. Decide what happens to shares more than 15% under basis: wait, sell, or allow
   a lower call strike. Today they just sit.
4. Test "wait longer" instead of "skip" on real intraday recordings.
5. Get real daily history first. It answers section 6 and costs the least.

## 8. Limits

No early assignment (real calls can be exercised early, especially before
dividends), no dividends, commissions or taxes, fills at the quoted bid or ask,
closing prices only for daily runs, and a simple volatility surface. The same
author built the markets and the rules.
