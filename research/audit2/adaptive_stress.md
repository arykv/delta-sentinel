# Adaptive stress: a learned 24 h BTC shock vs the fixed 5%

## Pre-registration (written 17 Dec 2026 before any fit or result; committed before the script was run)

Nothing in this section is edited after results exist. Deviations, if any, are listed under "Results".

**Why.** Sentinel's budget check uses a fixed instant shock: BTC -5% and +5%, each with IV +10 pts
(supervisor.ADMISSION). research/audit2/stress_coverage.py found the held book's real 24 h loss within that
estimate in 94.53% of held hours, with every breach in one crash where BTC moved beyond +-5%. The question here:
can a model fitted on past candles predict, at each hour, how big the next-24 h BTC move can get, and does that
beat the fixed 5% out of sample?

**Data.** data/btc_1h.json (read-only): 10,000 contiguous Delta BTCUSD hourly candles, 23 Oct 2025 17:00 UTC to
14 Dec 2026 08:00 UTC (`time` = candle open). Hour t is "known" at the close of candle t.

**Target.** y_t = |close(t+24) / close(t) - 1|, the end-to-end absolute 24 h BTC move (the same quantity the
fixed +-5% instant shock brackets). Secondary, reported but not graded: the worst intra-window excursion
max over the next 24 candles of max(high/close(t) - 1, 1 - low/close(t)).

**Target quantile.** tau = 0.99 (the 99th percentile of y_t given the features). Chosen before running; no other
tau is fitted for the graded test.

**Features (all from candles at or before t).** Hourly log returns r. x1 = |r_t| (1 h), x2 = sqrt(sum r^2) over
the last 6 h, x3 = over the last 24 h, x4 = over the last 168 h (7 d), x5 = (max high - min low) / close(t) over the
last 24 candles, x6 = |close(t)/close(t-24) - 1|. Plus an intercept. No scaling beyond these raw fractions.

**Model.** Linear quantile regression (pinball loss at tau = 0.99) solved exactly as a linear program with
scipy.optimize.linprog (HiGHS). Predicted shock = max(0, x . beta).

**Split (chronological, no refitting).** Usable hours: t with 168 h of history and t+24 inside the data.
Train = the first 70% of usable hours; a 24 h embargo follows (so no training target overlaps a test hour);
test = everything after the embargo. Coefficients are fitted once on train and frozen to
data/adaptive_stress_model.json; the test period is never used to fit, tune or choose anything.

**Baseline.** Fixed shock 5% at every hour.

**Metrics on test.**
(a) Coverage = share of test hours with y_t <= predicted shock, learned vs fixed 5%.
(b) Average shock width = mean predicted shock over test hours (fixed: 5.00%).
(c) Crash regime = test hours in the top decile of x3 (24 h realised vol at t) within the test period; coverage of
learned vs fixed there, and average learned width there.
Also reported: day-block bootstrap 95% CI of the coverage difference (learned - fixed), 10,000 draws, seed
20261217; coverage on the fixed shock's own breach hours (y_t > 5%); the max(5%, learned) variant, which by
construction can only widen the shock (its coverage >= fixed, its width >= 5%).

**Success (pass/fail, decided only by these).** PASS if either
1. learned coverage >= fixed coverage AND learned average width < 5.00%; or
2. learned coverage in the crash regime > fixed coverage in the crash regime AND learned overall average width
   <= 5.50% (within 10% of the fixed width = "similar width").
Otherwise FAIL.

**What happens next.** Only on PASS is the model wired into the live check, and then only as max(5%, learned):
it can make Sentinel stricter (smaller allowed size) and never looser. On FAIL nothing is wired and the result is
published here as a failure.

**Expected (written before running).** BTC's 24 h |move| exceeds 5% on a few percent of hours, so fixed coverage
should be around 95-98%. A tau = 0.99 model should cover more in high-vol hours but may need an average width above
5% to do so; criterion 1 may fail and criterion 2 is the more likely route. Overlapping 24 h windows make hourly
observations heavily dependent: the effective sample is days, not hours, and the test period holds only a few
large-move episodes.

Run: `.venv/bin/python research/audit2/adaptive_stress.py` (writes research/audit2/out/adaptive_stress.json and
data/adaptive_stress_model.json only).

## Results (run 17 Dec 2026; numbers copied from research/audit2/out/adaptive_stress.json)

No deviations from the pre-registration in the graded test. One post-hoc comparison was added after the result
was seen and is labelled as such below.

**Split.** 9,808 usable hours. Train 6,865 hours (30 Oct 2025 17:00 to 12 Aug 2026 17:00 UTC), 24 h embargo, test
2,919 hours (13 Aug 2026 18:00 to 13 Dec 2026 08:00 UTC, 123 UTC calendar days). Frozen coefficients:
data/adaptive_stress_model.json (intercept 0.02139, |r_1h| -0.2003, rv_6h -0.2839, rv_24h 0.1689, rv_168h 0.3489,
range_24h 0.8427, |move_24h| -0.5240). The negative weights sit on features that are strongly correlated with the
positive ones; individual coefficients should not be read as effects.

**Test (held out, never fitted on).**

| | learned (tau 0.99) | fixed 5% | max(5%, learned) |
|---|---|---|---|
| coverage, all 2,919 test hours | 95.72% | 91.09% | 95.79% |
| average shock width | 6.60% | 5.00% | 6.73% |
| coverage, crash regime (292 hours, top decile of 24 h realised vol, 21 days) | 91.10% | 68.49% | 91.10% |
| average width in crash regime | 11.95% | 5.00% | 11.95% |
| coverage of the worst intra-window excursion (secondary) | 92.57% | 84.69% | 92.60% |

Coverage difference learned - fixed, day-block bootstrap 95% CI: +2.69 to +6.81 points (all test hours, 123 days);
+11.40 to +33.23 points (crash regime, 21 days). In sample (train) the learned model covered 99.02% at 6.33% average
width, against 95.99% for the fixed 5%.

**Verdict: FAIL.**
- Criterion 1 (coverage >= fixed AND average width < 5.00%): coverage passes (95.72% vs 91.09%), width fails
  (6.60%). FAIL.
- Criterion 2 (crash-regime coverage > fixed AND average width <= 5.50%): crash coverage passes (91.10% vs
  68.49%), width fails (6.60% > 5.50%). FAIL.

The learned shock covers more hours, and many more in the high-vol regime, but it does so by being wider on
average than the pre-registered "similar width" limit. As pre-registered, nothing is wired into Sentinel.

**Post-hoc (not pre-registered).** A fixed shock as wide as the learned one on average (6.60%) covers 95.38% of test
hours (learned 95.72%) and 77.74% of crash-regime hours (learned 91.10%). A fixed 5.5% covers 92.67% and 71.58%.
So the overall coverage gain is almost all width; the learned model's real contribution is moving width into the
high-vol hours, where it covers about 13 points more than an equally wide fixed shock. That is a hypothesis for a
new pre-registered test, not a result of this one.

**Weak spots.**
- Miscalibrated out of sample: a tau = 0.99 model covered 95.72% on test (99.02% in sample). Test realised moves
  were larger than in training (fixed 5% coverage fell from 95.99% in train to 91.09% in test).
- It reacts after the first big candle, not before. The 2 Dec 2026 07:00 to 3 Dec 08:00 episode (26 hours, worst
  24 h |move| 14.32%) was covered in 1 of 26 hours (learned shock 5.75% to 8.82%); the worst single miss was
  2 Dec 19:00 UTC (move 14.13%, learned 5.87%). The 18-19 Aug episode (30 hours, max 11.73%) was covered in 6 of 30.
  The 17-18 Sep and 20-21 Sep episodes (13 and 19 hours) were covered in 2 and 3 hours.
- 125 test hours missed by the learned shock; 2 of them were covered by the fixed 5% (the learned shock was below
  5% there). The learned shock was below 5% in 736 of 2,919 test hours; above 5% in 74.79%.
- Effective sample is small: overlapping 24 h windows, 123 test days, 21 crash-regime days, and 35
  contiguous runs of fixed-5% breach hours in the test period, clustered in a few multi-day windows.
- Target is BTC's move, not the book's loss: it says nothing about IV jumps beyond +10 pts or smile effects.

Last bar on disk (14 Dec 2026 08:00 UTC): learned 24 h 99% shock 6.39% (not used by Sentinel).
