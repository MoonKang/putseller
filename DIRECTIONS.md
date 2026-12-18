# Directions: preserve capital, earn yield, keep market exposure

Based on `experiments/portfolio.py` (synthetic markets, 10 seeds, 4% cash rate,
no dividends, taxes or commissions). Tables: `experiments/results/portfolio.txt`.

## Three buckets instead of one strategy

| bucket | job | candidates |
|---|---|---|
| core | market exposure | index fund, optionally with a trend rule |
| income | yield from selling options | stock wheel, index puts |
| reserve | protection and dry powder | T-bills or a money market fund |

## What the test showed (average of four random four-year markets)

| mix (of $500k) | return/yr | worst fall |
|---|---|---|
| index only | 0.1% | -32.6% |
| T-bills only | 4.1% | 0.0% |
| 40 wheel + 60 T-bills | 4.0% | -2.8% |
| index put selling (fully cash secured) | 4.2% | -14.3% |
| 60 index + 40 T-bills | 2.0% | -18.3% |
| 50 index + 40 wheel + 10 T-bills | 2.1% | -19.0% |
| 50 trend-filtered index + 40 wheel + 10 | 3.0% | -11.9% |

- These markets were poor for stocks (index about flat), so they cannot say how
  much index to hold.
- Interest on cash matters more than any rule tested so far.
- The wheel sleeve itself did not beat T-bills on average (about 3.9% against
  4.1%). It did in the rising market (about 11%) and lagged when stocks slid.
- 50 index + 40 wheel behaved much like 60 index + 40 T-bills. Any new idea
  should be measured against a plain index + T-bill mix with a similar worst fall.
- The trend rule cut the worst fall, helped in a slow bear, and cost return in a
  crash that rebounded (2.2% against 6.2%).

## Candidates, in the order I would take them

1. Earn interest on put collateral and idle cash (check what the broker pays and
   whether T-bill funds count as collateral).
2. State the goal as numbers: largest acceptable fall, and yield wanted above T-bills.
3. Test on real history, with the index + T-bill mix as the benchmark.
4. Core + income + reserve, rebalanced on a schedule.
5. Compare index puts with stock puts for the income bucket.
6. Keep upside: no calls on the core; calls on only part of assigned shares.
7. Limit the tail: put spreads, or a per-stock loss review (not yet modelled).
8. More names with smaller size each (not yet tested).
9. Intraday timing last: it has not beaten a timer.
