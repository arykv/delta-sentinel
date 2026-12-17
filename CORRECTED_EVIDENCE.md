# Corrected evidence: checks on five reviewer findings

**Written:** 17 Dec 2026. **Scope:** read-only checks. Every new script and output is under `research/audit2/`; the machine-readable copy is `data/corrected_evidence.json`. No existing file was changed. The frozen v3 (`tqe.py`, `data/tqe_model.json`) and the forward test were not touched. The unseen-period replay was **not** run.

**Basis:** the audited continuous-account runs `research/audit/out/modes_<policy>.json` → `continuous` (one $40,000 account, 17 Sep 2026 00:00 UTC onward, engine `research/audit/engine.py`).

**Reproduction checks:**
- `fixed_run.py 0.05` re-runs H through the engine. Equity, stress and size paths are identical to `modes_H_matched_v3.json` (max difference 0).
- `lib.fees()` reproduces every `delta_fees_usd` and `option_notional_usd` in `data/delta_case.json` exactly.
- `build_evidence.py` reproduces the handover's E−H paired figures exactly: −$1,470.50, t −0.32, CI [−11,429, +4,794].
- No network calls were made: a cache miss raises an error.

| # | Reviewer finding | Verdict |
|---|---|---|
| 1 | H is not exposure-matched (0.260 vs 0.058) | **Confirmed.** Exact ratio is **4.51×** (the 4.48× came from rounded values). The label "matched" is inaccurate. |
| 2 | A at the common end is $21,173.52 (−47.07%) | **Confirmed.** $21,173.52, −47.07% at 10 Dec 2026 00:00 UTC. |
| 3 | The frozen ridge is not clean on U1/U2 | **Confirmed.** U1 uses parameters fitted on later data. U2 is in-sample. |
| 4 | Forecast-metric figures | **All reproduce** (41.9%, 54.6%, 19.2%). The "holdout" was used for model selection, so it is a validation set. None of the weekly-block CIs excludes zero. |
| 5 | Stale +9.1% claims | **Confirmed.** 15 file:line locations still show it or regenerate it, listed in §6. 8 of them are not in the handover's §3.6 list. |

---

## 1. Exposure matching

### 1a. What the columns mean, and where 0.05 came from

**The "0.260 / 1.106" and "0.058 / 0.082" columns:**
- Each is a mean of the engine timeline field `size_held` (`engine.py`, `step()`).
- `size_held` = the sum over the two bots of each bot's per-leg position size, in BTC.
- The first number averages over all 2,017 hours. The second averages over in-market hours only.
- Source: `/private/tmp/.../handover/D_metrics.json`, keys `avg_btc` and `btc_when_in`. Recomputed here: E 0.2605 / 1.106, H 0.0578 / 0.082.

**Where 0.05 came from:**
- `study_v3_table.py` `main()` sets H's size to `round(E avg_size_per_request, 2)`.
- In `data/study_v3_table.json` → `policies.E_v3_tqe`: `accepted_btc / requests` = 6.9 / 137 = **0.0504**.
- That figure is:
  - measured in the 12 separate weekly-mark runs;
  - **per bot, per entry request**;
  - averaged over all 137 requests, **128 of which were held or skipped at size 0**.
- It was introduced in commit `28265bd`, whose message says "fixed size at v3's exposure". `research/policies.py:14` hard-codes 0.05.
- For comparison:
  - The same ratio in the continuous run is 5.8 / 125 = 0.0464 (`modes_E_v3_tqe.json` → decisions).
  - v3's 8 continuous trades were sized 0.1–1.0 BTC per bot, mean 0.725.

**Verdict: "matched" is not accurate as an exposure match.** H matches only v3's mean size per entry request, zeros included. That is not exposure. `study_v3_table.py`'s docstring words this correctly: "average accepted size per request (HINDSIGHT)". Three other places call it exposure, which is wrong:
- `STUDY_V3.md` l.138 and l.175;
- handover l.127 and l.166 ("v3's average exposure").

### 1b. v3 vs H on three exposure measures

All measures are means over the 2,017 common-period hours, with flat hours counted as 0. Source: `research/audit2/out/exposure_match.json`.

| Measure | v3 (E) | H (0.05 BTC) | v3 ÷ H | H's error vs v3 |
|---|---|---|---|---|
| (a) BTC size held, sum of both bots, per leg | 0.2605 | 0.0578 | **4.51×** | −77.8% |
| (b) Portfolio stress, $ | 541.78 | 154.87 | 3.50× | −71.4% |
| (c) Open option notional, $ | 39,701 | 9,061 | 4.38× | −77.2% |
| Hours in the market | 475 (23.5%) | 1,430 (70.9%) | — | — |

How each measure is defined:
- **(b) Stress** = −min over the two scenarios (−5% spot with +10 vol points, +5% spot with +10 vol points) of the Black-Scholes P&L of all open legs. This is the engine's and v2's measure.
- **(c) Open notional** = Σ |qty| × BTC mark over open legs, which equals 2 × `size_held` × S.
- (a) counts per-leg size. Summing over both legs doubles it for every policy, so the ratio is unchanged.

### 1c. Exploratory fixed-size runs, each matched to v3 on ONE measure

These are **exploratory, post hoc and in-sample**, so they are hindsight sizes like H.
- **Rules:** identical to H — `stops=True, stop_scaled=True`, continuous mode, 1.5% cost, fills 1 h later.
- **How the size was chosen:**
  - Search on the matching measure only, never on P&L: s ← s × target / measure(s), starting from 0.05, on a 0.001 BTC grid.
  - Both grid neighbours of the result were also run, and the one with the smallest error was kept.
  - Every size tried is listed in `exposure_match.json` → `evaluated_sizes`.
- **Paired CI:** v3 minus the run, from daily P&L differences; 12 weekly blocks resampled, 10,000 resamples, seed 0. This is the handover's own method, checked above. Source: `research/audit2/out/paired_matched.json`.
- **No single size matches all three measures.** Matching one leaves errors of up to 28.7% on the others.

| Matched on | Size, BTC per bot | Match error | Error on (a) / (b) / (c) | End equity | Return | Max DD | Trades | Delta fees | Traded notional | v3 minus this: total, t, 95% CI |
|---|---|---|---|---|---|---|---|---|---|---|
| (a) BTC held | 0.225 | −0.13% | −0.13 / +28.71 / +2.74% | $38,431.83 | −3.92% | −7.51% | 34 | $153.36 | $1,536,917 | −$216, −0.05, [−9,668, +7,432] |
| (b) Stress | 0.175 | +0.11% | −22.33 / +0.11 / −20.09% | $38,780.31 | −3.05% | −5.89% | 34 | $119.28 | $1,195,380 | −$564, −0.13, [−9,935, +6,398] |
| (c) Open notional | 0.219 | +0.00% | −2.80 / +25.28 / 0.00% | $38,473.65 | −3.82% | −7.32% | 34 | $149.27 | $1,495,933 | −$257, −0.06, [−9,666, +7,301] |
| v3 (E), reference | — | — | — | $38,216.30 | −4.46% | −11.18% | 8 | $97.23 | $1,057,261 | — |
| H 0.05, reference | 0.05 | — | −77.8 / −71.4 / −77.2% | $39,686.80 | −0.78% | −1.63% | 34 | $34.09 | $341,608 | −$1,470, −0.32, [−11,429, +4,794] |

**Reading:**
- Every exposure-matched fixed size ended slightly above v3, by $216–$564, with a smaller drawdown.
- No difference is distinguishable from zero.
- All matched runs take the same 34 trades as H: the scaled stop makes the trade list independent of size.
- The handover's "v3 loses to 0.05 BTC by $1,470" compared v3 with a book carrying about ¼ of its exposure.

---

## 2. Common endpoint, all policies

**Common end:** 10 Dec 2026 00:00 UTC (unix 1796860800).
- This is the earliest final timestamp among the 10 saved paths. Every path shares the same 2,017 hourly points up to it (asserted in the script).
- Only A runs past it, by **36 h**, to 11 Dec 12:00.
- Every other policy was already flat at the common end.

**Conventions:**
- Equity is the engine's hourly mark: cash + Σ qty × last option mark, with no exit cost.
- MDD is measured from $40,000 over the common period.
- Trades = entries filled on or before the common end.

Source: `research/audit2/common_endpoint.py` → `out/common_endpoint.json`.

| Policy | Equity at common end | Return | Max DD | Trades (open at end) | Own end (UTC) | Equity at own end | Return at own end |
|---|---|---|---|---|---|---|---|
| A_unmanaged | **$21,173.52** | **−47.07%** | −62.71% | 46 (1 open) | 11 Dec 12:00 | $23,095.88 | −42.26% |
| B_stops | $33,079.62 | −17.30% | −30.35% | 34 (0) | 10 Dec 00:00 | same | same |
| C_v2 | $30,392.34 | −24.02% | −28.70% | 22 (0) | same | same | same |
| D_fixed_0.22 | $33,296.16 | −16.76% | −18.46% | 43 (0) | same | same | same |
| **E_v3_tqe** | **$38,216.30** | **−4.46%** | −11.18% | 8 (0) | same | same | same |
| F_vol_target | $37,535.97 | −6.16% | −19.54% | 34 (0) | same | same | same |
| G_drawdown_only | $12,578.19 | −68.55% | −71.65% | 28 (0) | same | same | same |
| H_matched_v3 | $39,686.80 | −0.78% | −1.63% | 34 (0) | same | same | same |
| K_fixed_fractional | $33,197.61 | −17.01% | −18.41% | 44 (0) | same | same | same |
| T_drawdown | $27,283.32 | −31.79% | −42.34% | 29 (0) | same | same | same |
| Z cash (by definition, no run) | $40,000.00 | 0.00% | 0.00% | 0 | — | — | — |

**A's open position at the common end:**
- One Straddle 3d: C-BTC-48000-111226 and P-BTC-48000-111226, 1 BTC each.
- Its liability at mark was $2,999.47.
- If bought back at mark × 1.015: equity $21,128.53 (−47.18%).

**Effect on the v3 vs A comparison:** on the common period, v3 minus A = **+$17,042.78 (42.61 pp)**. At A's own end the handover reported +$15,120.42 (37.80 pp). The handover's 36 extra hours therefore *understated* v3's lead over A. A's max drawdown is unchanged, because its trough came earlier.

---

## 3. Fees on the common period

**Rule:** `delta_case.py`'s per-leg fee = min(taker rate × spot × size, premium rate × premium × size).
- Rates come from `data/delta_case.json` → `fee_rates`: taker 0.0001, premium 0.035, read from Delta India `/v2/products/C-BTC-46400-171226`. They were not refetched.
- Entry fees are exact. Early-exit fees (stops, margin calls) are estimated. Settlement fees are excluded. GST is excluded.
- Only events on or before 10 Dec 00:00 UTC are counted.

| Policy | Delta fees | Entry | Early exit (est.) | Minus v3 | Traded notional | Volume v3 gives up |
|---|---|---|---|---|---|---|
| A_unmanaged | $702.01 | $691.89 | $10.12 | **+$604.78** | $7,034,780 | 85.0% |
| B_stops | $681.69 | $528.16 | $153.52 | +$584.46 | $6,831,594 | 84.5% |
| T_drawdown | $618.48 | $449.68 | $168.80 | +$521.25 | $6,196,429 | 82.9% |
| F_vol_target | $580.67 | $461.50 | $119.16 | +$483.44 | $5,821,378 | 81.8% |
| G_drawdown_only | $473.99 | $435.28 | $38.71 | +$376.76 | $4,751,552 | 77.7% |
| C_v2 | $328.15 | $228.00 | $100.15 | +$230.92 | $3,284,555 | 67.8% |
| D_fixed_0.22 | $158.45 | $145.38 | $13.07 | +$61.22 | $1,587,734 | 33.4% |
| K_fixed_fractional | $153.99 | $141.95 | $12.04 | +$56.76 | $1,543,022 | 31.5% |
| **E_v3_tqe** | **$97.23** | $79.82 | $17.41 | 0 | $1,057,261 | — |
| H_matched_v3 | $34.09 | $26.41 | $7.68 | −$63.14 | $341,608 | v3 trades 3.1× H's volume |

**Results:**
- **Fees given up by v3 relative to A on the common period: $604.78.** This is identical to the handover's own-end figure. All of A's entries were filled before the common end, and its only later event is a settlement, which the fee rule excludes.
- The same holds for every policy, so each common-period fee equals its own-end fee.
- T, G and K fees are new; the handover listed them as "n/a".
- The exposure-matched fixed sizes in §1c would generate $119–$153 in fees, more than v3's $97.23.

---

## 4. Temporal leakage: U1/U2 vs the ridge training window

Source: `research/audit2/forecast_check.py` → `out/forecast_check.json`; `research/unseen/PREREG_UNSEEN.md`.

| Item | UTC dates |
|---|---|
| `data/btc_1h.json` (training series) | bars 23 Oct 2025 17:00 → 14 Dec 2026 08:00 |
| Ridge 80% training part, 72 h | feature times 22 Nov 2025 19:00 → 16 Jul 2026 13:00; targets to 19 Jul 2026 13:00; feature returns from 23 Oct 2025 |
| Selection holdout, 72 h | feature times 16 Jul → 13 Sep 2026; targets to 16 Sep 2026 19:00 |
| **Frozen model** (`data/tqe_model.json`) | refit on train + holdout: targets 22 Nov 2025 19:00 → 16 Sep 2026 19:00. Recomputed refit = frozen file (max abs diff 0.0) |
| U1 | windows ending on or before 20 Nov 2025 (prereg l.18, l.44). Prefetched span starts 18 Apr 2024 (`prefetch_2024-04-18_2026-09-17.json`, 882 days). The eligible-window list was never computed, so U1's exact start is not established. |
| U2 | 20 Nov 2025 → 17 Sep 2026 |

**Verdict:** evaluating the frozen ridge on U1 or U2 would **not** be prospective or clean.

**U1 problems:**
- Every U1 decision would use six parameters per horizon estimated only on later data (22 Nov 2025 – 16 Sep 2026).
- The ridge-vs-EWMA choice was made on a Jul–Sep 2026 holdout.
- The last U1 week's 168 h realised-vol windows (decisions 13–19 Nov 2025) run past 22 Nov 2025 into the training-target span.
- U1 returns from 23 Oct 2025 onward are training-feature inputs.
- The size of the bias is not established.

**U2 problems:**
- U2 contains the ridge's entire training-target span and its selection holdout, so the forecast would be scored on the volatility it was fitted to.
- Also inside U2: F_vol_target's reference vol (0.3381, the median of 8 Apr – 16 Sep 2026; `study_v3_table.py` `ref_vol()`).

**What the pre-registration does and does not cover:**
- It discloses the ridge issue (l.16–19) and adds E_ewma as a control.
- Its confirmatory endpoints (l.71–72) still test the frozen-ridge v3 on U1 and U2.
- Only E_ewma avoids the fitted-forecast leak, and it is a different policy.

**Also noted (a mismatch, not a leak):** the ridge was trained on `data/btc_1h.json` (BTCUSD candles; `replay.py:5`), but the engine forecasts on `MARK:BTCUSD` (`study.Market.und`).

### PROPOSED point-in-time design (proposal only: not implemented, not run)

1. **Refit schedule.** At each window start t0, refit the ridge with the same features, alpha 10 and 6 h stride. Use only samples whose target window ends at or before t0 (purge). Fit the standardisation inside each fit.
2. **Gap.**
   - Training targets must end before the first decision of the window they serve.
   - If ridge vs EWMA is re-chosen, use the last 20% of the purged training set, with a gap of h hours (72 or 168) between its train and validation parts so that no target windows overlap.
   - Otherwise fix "ridge" in advance and drop selection.
3. **Warmup.** Require at least as many training samples as the frozen fit used (944 at 72 h), about 236 days. Declare before any run what happens to earlier windows: run them with E_ewma, or exclude them.
4. **One series.** Train and forecast on the same `MARK:BTCUSD` series from `UnseenMarket.und`.
5. **Other leaks.** Make F's reference vol point-in-time: the median trailing 7-day RV over the 160 days before each t0.
6. **Audit trail.**
   - Write each refit's training span and parameters to a log.
   - Record the change under "Deviations" in `PREREG_UNSEEN.md` before any U run.
   - Score forecasts with one forecast per decision day and a weekly block bootstrap, because targets overlap.

---

## 5. Forecast metrics

| Figure | Quoted | Recomputed | Relative reduction | What it is | Overlap-aware 95% CI |
|---|---|---|---|---|---|
| Holdout, 72 h | 0.3962 vs EWMA 0.6819 | 0.39625 vs 0.68191 | **41.9%** | Last 20% of pre-study samples: n = 237 (train 944). Feature times 16 Jul – 13 Sep 2026; targets to 16 Sep 2026. | EWMA − ridge loss [−0.098, +0.971], 9 weekly blocks |
| Holdout, 168 h | 0.3251 vs 0.7160 | 0.32507 vs 0.71597 | **54.6%** | n = 233 (train 932). Feature times 13 Jul – 9 Sep 2026; targets to 16 Sep 2026. | [−0.140, +1.069], 9 blocks |
| In-study | 0.235 vs implied 0.291 | 0.23500 vs 0.29094 | **19.2%** | n = 53 TQE assessments (study_v3 weekly runs, crash window excluded). Decisions 17 Sep – 12 Dec 2026 12:00, 32 distinct days, horizons 48–192 h. | implied − forecast loss [−0.069, +0.252], 10 weekly blocks |

**What each holdout is:**
- **Overlapping targets.** Samples are 6 h apart. Each 72 h target overlaps the next 11 samples; each 168 h target overlaps the next 27.
- **No purge or embargo between train and holdout.**
  - At 72 h, 11 training targets overlap the holdout, and the last training target ends 66 h after the first holdout sample starts.
  - At 168 h: 27 overlapping targets and 162 h.
- **It was used for model selection.** `tqe.py` l.94–96 picks the lower-QLIKE model. It is therefore a **validation set, not a clean test**.
- **The deployed model is a different fit.** It was refit on train + holdout (`tqe.py` l.97). The 0.3962 belongs to the 80% fit, not to the deployed model.
- **Selection bias is limited.** Only a binary choice was made; features and alpha were fixed in the docstring beforehand.

**The in-study check:**
- It is out-of-sample for the ridge parameters, because every decision falls after the 17 Sep 2026 cutoff.
- But it covers the retrospective design weeks, and only the hours where the TQE ran (not locked or held).
- The forecast beat implied vol in only **45.3%** of the 53 observations. Its lower *mean* QLIKE is driven by a minority of cases.

**Limits:**
- None of the three CIs excludes zero. They are crude: only 9–10 blocks.
- These are **forecast-loss** improvements only. No trading-return improvement from the forecast is established here.

---

## 6. Stale claims still showing the weekly-accounting headline

Source: `research/audit2/stale_claims.py` → `out/stale_claims.json`. The briefing PDF and PNGs are binary and were not scanned.

**Note:** `web/index.html` (and `server.py`) gained uncommitted edits from another session while this check ran, so its line numbers moved. Current working-copy lines are given, with the HEAD line in brackets.

| File:line | What it shows | Caveat nearby? |
|---|---|---|
| `FINALS_PREP.md:99` | "Numbers you can say": v3 **+9.06%** (bold), sum of 12 one-week runs | Retrospective label only; no continuous figure |
| `WHERE_WE_ARE.md:22` | "12-week result … **+9.1%**" | l.31 says it "needs a caveat"; not retracted |
| `WHERE_WE_ARE.md:31` | "The +9.1% needs a caveat" | — |
| `RESULTS.md:22` | Net, sum of 12 one-week runs, +9.06% | l.16–18 week-cut caveat |
| `CONTEXT_FOR_GPT.md:145` | same table row, +9.06% | caveat above |
| `STUDY_V3.md:17` | "v3 made **+9.06%**, with no losing week" | "measured the study's way" |
| `STUDY_V3.md:34` | Table row, v3 +9.06% | l.10 caveat |
| `STUDY_V3.md:93` | Cost sensitivity, +9.06% | — |
| `STUDY_V3.md:173` | Trial ledger: "net +9.06%" | — |
| `briefing/DELTA_SENTINEL_MASTER_BRIEFING.md:86` | +9.06% row | caveat above |
| `briefing/DELTA_SENTINEL_MASTER_BRIEFING.html:7` | same row, rendered HTML (the PDF presumably too, not scanned) | — |
| `web/index.html:468` (HEAD: l.426) | **Live dashboard lede:** "Sentinel v3 made `${p2(E.sum_of_weeks_pct)}`" (renders the weekly sum) | — |
| `web/index.html:475` (HEAD: l.433) | Dashboard table column of `sum_of_weeks_pct` | the next lines explain the weekly method |
| `briefing/src/BRIEFING.template.md:86` and `briefing/fill.py:208` | The template and filler that regenerate the +9.06% row | — |

**Not stale:**
- `README.md:61` retracts the +9.1%.
- `STUDY_V3.md:81` shows +$3,625 next to the settlement figure −$635, as a contrast.

**H described as "v3's exposure" (§1):** `STUDY_V3.md:138`, `STUDY_V3.md:175`, `SENTINEL_INDEPENDENT_AUDIT_HANDOVER.md:127`, `:166`.

**Missing from the handover's §3.6 list (8):** `web/index.html:468`, `web/index.html:475`, `briefing/DELTA_SENTINEL_MASTER_BRIEFING.html:7`, `briefing/src/BRIEFING.template.md:86`, `briefing/fill.py:208`, `STUDY_V3.md:93`, `STUDY_V3.md:173` and `WHERE_WE_ARE.md:31`.

---

## 7. What changed vs the handover

1. **The H label is wrong.**
   - 0.05 is v3's mean size per entry request, zeros included (6.9/137 per bot, weekly runs). It is not v3's exposure.
   - On time-weighted BTC held, v3 carries **4.51×** H. On stress it carries 3.50×, and on open notional 4.38×.
   - The handover's "v3 loses to 0.05 BTC by $1,470" compares unequal risk.
2. **New exploratory controls (hindsight, in-sample).** Fixed sizes with H's rules, each matched to v3 on one measure:
   - 0.225 BTC per bot matches BTC held;
   - 0.175 matches stress;
   - 0.219 matches open notional.
   - All three ended above v3, by $216–$564, with a smaller drawdown (−5.9% to −7.5% vs −11.18%). None of the differences is significant.
   - The conclusion "v3 adds nothing measurable over fixed sizing with the same stop" stands, now on an exposure-matched basis.
3. **Common endpoint.**
   - A is −47.07% ($21,173.52) at 10 Dec 00:00, not −42.26%.
   - v3's lead over A is $17,042.78 (42.61 pp), not $15,120.42 (37.80 pp).
   - Every other policy's numbers are unchanged, because they already ended at the common end.
   - Not recomputed here: the handover's A-only derived columns (Sharpe, Sortino, ES, worst day) used 85 days (`D_metrics.json` `n_days` 85) instead of 84.
4. **Fees.**
   - Unchanged on the common period: A − v3 = **$604.78**, and v3 gives up 85.0% of A's volume.
   - T, G and K fees are now computed: $618.48, $473.99 and $153.99.
5. **Forecast.**
   - All QLIKE figures reproduce exactly. The ridge holdout is a validation set used for selection, with overlapping and unpurged targets.
   - The deployed model was refit including the holdout.
   - The overlap-aware CIs include zero for the holdout and the in-study comparisons alike. The forecast beat implied vol in under half of the in-study cases.
   - The handover's "Ridge beats EWMA and implied vol" should read "lower mean QLIKE, not statistically established".
6. **The unseen test as pre-registered is not a clean test of frozen v3.** U1 has look-ahead parameters; U2 is in-sample for the ridge and for F's reference vol. A point-in-time design is proposed in §4. It is not implemented.
7. **Stale +9.1% claims:** 15 file:line locations are listed in §6, including the live dashboard lede, which the handover missed.

**Contradictions found:** the handover's own table gives v3 0.260 BTC and H 0.058 BTC, but the same document labels H as "v3's average exposure" (l.127, l.166). Nothing failed to run. Every number above was produced by the scripts in `research/audit2/` or read from the named files.
