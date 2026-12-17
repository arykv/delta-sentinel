# Pre-registration: Sentinel on untouched Delta option history (before 17 Sep 2026)

Written 16 Dec 2026 ~04:15 IST. At this point:
- the full expired-options catalogue is still being fetched;
- no option price from before 16 Sep 2026 has been replayed;
- no policy has been run on any window before 17 Sep 2026.

This file is committed before any such run. Anything done differently later is logged under "Deviations".

## Why this data is untouched
Every Sentinel version (v1, v2, v3) was designed on the 12 study weeks (17 Sep–10 Dec 2026) and the crash in them.
We believed Delta's option history started in September 2026. Our first catalogue fetch stopped at 10,000 rows
(expiries from 16 Sep 2026). Delta's public API in fact pages much further back, so these option prices have never
been seen by anyone on the team.

One caveat is known in advance. v3's volatility forecast (a ridge regression) was fitted on BTC hourly returns from
23 Oct 2025 to 17 Sep 2026. It never saw option prices or trade outcomes.
- **U1 windows (ending on or before 20 Nov 2025):** its 6 parameters were estimated on later data.
- **U2 windows (20 Nov 2025 → 17 Sep 2026):** it was fitted on the same volatility it forecasts.

The trading rules, thresholds and the health model contain nothing fitted on this period. The health model is
re-fitted per window, using only data from before that window. The trading rules and thresholds are unchanged since
their freeze.

To isolate the forecast's in-sample advantage, we also report v3 with the TQE's own pre-registered baseline forecast,
EWMA with a 72-hour half-life. It has no fitted parameters.

## Data (Delta Exchange India public API, GET only, no key)
- **Options:** the `/v2/products` expired BTC call/put catalogue, paged to its end
  (`research/unseen/fetch_catalog.py`; raw pages with SHA-256).
- **Prices:** `MARK:<option>` hourly candles from launch to settlement + 2 h, and `MARK:BTCUSD` hourly candles. Raw
  responses go to `research/cache/raw/` with SHA-256.
- **No option prices are invented.** A decision hour whose chosen option has no mark is logged as `no_listing`, as in
  the study.

## Windows (fixed by rule, not by outcome)
- **Window grid:** consecutive 7-day windows, Thursday 00:00 UTC, the same grid as the study (k = 1, 2, …):
  t0 = 17 Sep 2026 − 7k days, back to the earliest eligible window.
- **Eligible window:**
  1. at least 120 days of `MARK:BTCUSD` hourly history before t0; and
  2. t0 is at least 30 days after the earliest settlement in the catalogue, so all tenors are listed.
- **Excluded windows** are listed with the reason. The only allowed reason is a data outage: more than half of the
  window's 14 bot-decisions have no listing or no mark.
- **Sub-periods:** U1 = windows ending on or before 20 Nov 2025; U2 = the rest, up to the window ending 17 Sep 2026.

## Policies (frozen; definitions in `research/policies.py`, identical to the study's)
| Code | Policy |
|---|---|
| A | original bots |
| B | 10% stops |
| C | v2 rules only |
| D | fixed 0.22 BTC |
| E | v3 |
| E_ewma | v3 with the EWMA forecast |
| F | volatility target |
| H | 0.05 BTC |
| T | drawdown lock |
| G | drawdown lock without stops |
| K | fixed fractional 0.22 BTC per $40k |
| Z | never trade |

Costs, fills, stops, margin model, budget ($3,000) and health thresholds are all as in the study.

## Accounting (validated engine `research/audit/engine.py`)
The engine reproduces `study.simulate` to the cent on all 12 study weeks for 9 policies (`research/audit/validate.py`).
- **Primary:** continuous accounting. One $40,000 account over all eligible windows in a sub-period. Positions carry
  over; decisions stop at the last window's end; open positions then run to settlement.
- **Also reported:** the study's weekly mark method, and weekly liquidation at mark × (1 + 1.5%).

## Endpoints
**Confirmatory**, separately for U1, U2 and U1+U2:
- E (v3) vs C (v2), D (0.22 BTC), A (original) and Z (cash).
- Measure: the difference in continuous net P&L, as the paired weekly P&L difference. Weekly P&L is equity change
  between week boundaries.
- Uncertainty: 95% moving-block bootstrap CI (4-week blocks, 10,000 resamples).
- Multiple testing: Holm adjustment across the 4 comparisons.

**Secondary:**
- max drawdown, 5% expected shortfall of daily P&L, longest time under water;
- time in market, average BTC held, hours over budget;
- upside and downside capture versus A (daily P&L);
- gains missed and losses avoided versus A at trade level;
- random-skip placebo at E's realised skip rate (200 seeds);
- E_ewma vs E.

**Regime breakdowns** (labels fixed before results):
- the study's `regime()` labels per window;
- BTC realised-volatility tercile per window, using terciles of all eligible windows' realised vol;
- "bots profitable" vs "bots unprofitable": the sign of A's weekly-mark P&L in that window.

## What would count as evidence for Sentinel
| Strength | What would count |
|---|---|
| Strong | E beats C and D in both U1 and U2, with Holm-adjusted CIs excluding 0 |
| Weak | Point estimates favour E but CIs include 0 |
| Against | E trails D or C |

It also counts as evidence against if, in windows where A is profitable, E's upside capture is near 0 (abstention
only). Every result is reported, whatever it shows.

## Deviations
(none yet)
