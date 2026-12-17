# Delta Sentinel: final evidence (17 Dec 2026)

This file replaces the headline numbers in older notes. The derivations are in `CORRECTED_EVIDENCE.md`, the
machine-readable figures in `data/corrected_evidence.json`, and the scripts in `research/audit2/`.
Every number here was recomputed from repository data on 17 Dec.

## 1. Organiser requirements (Delta's "Prototype Guidelines", 14 Dec)
| Requirement | Status | Evidence / gap |
|---|---|---|
| Web app a judge can open | **Yes: local and hosted.** | https://sentinel-flax-psi.vercel.app was redeployed 17 Dec with the Portfolio tab (`/api/sup/presets` returns 200). The hosted copy is paper only: it uses the bundled quote recording while that is under 15 minutes old, then reads Delta's public tickers directly, and shows the quotes' age. |
| Real Delta APIs | **Public data: yes.** | Candles, tickers and the option chain come from `api.india.delta.exchange`. Option quotes have been recorded every 5 minutes since 16 Dec (`record_quotes.py`, still running). |
| "With your own API key" | **Login verified 17 Dec (testnet).** | Aryan created a Delta India Demo-account key. Signed read-only requests (position, open orders, demo wallet: $100) to `cdn-ind.testnet.deltaex.org` succeeded from the team laptop, with no IP-whitelist error. Sentinel then approved a 5-contract buy and built the exact order payload, and blocked a 30-contract buy over budget; nothing was sent. **Then, at 11:37 IST from the venue (Aryan approved):** a 2-contract BTCUSD perpetual limit buy at 1% below mark was placed (order 2182418438, state open), resized to 1 and cancelled on Delta's testnet; position and wallet were unchanged afterwards (`research/testnet/venue_order_test_17dec.md`). Aryan confirmed at the venue (17 Dec, ~11:45 IST) that the Demo-account key meets the requirement. |
| Shows place / resize / hedge / block | **Place, resize, cancel: yes on Delta testnet. Block: yes. Hedge: mock only.** | 17 Dec 11:37 IST, with Aryan's approval: order 2182418438 (2-contract BTCUSD perpetual limit buy) placed, resized to 1, cancelled; position and wallet unchanged (`research/testnet/venue_order_test_17dec.md`). Option order: Sentinel sized a short BTC strangle (19 Dec 46,800 call / 44,200 put) from 50 to 48 contracts a leg to fit a $50 stress budget, then sent both legs as post-only sell limits (17 Dec, with Aryan's approval): call 2182448417 filled 48 @ 405, put 2182448418 cancelled unfilled after 60 s (`research/testnet/option_order_17dec.md`). Over-budget orders were blocked with nothing sent. The perpetual hedge is tested only against the signature-checking mock. |
| One complete journey | **Yes, on paper (local and hosted).** | Portfolio tab, with a guided rail: order → cross-bot check → REDUCE → alternatives → apply → market shock → reduce-only proposal → apply → receipt with five labelled fields. The Delta orders for each step are shown as previews; place, resize and cancel were verified separately on testnet with a BTCUSD perpetual order (2182418438). One option order was sent from the laptop script on 17 Dec: Sentinel cut a short strangle from 50 to 48 contracts a leg; the call (2182448417) filled 48 @ 405 and the put (2182448418) was cancelled unfilled after 60 s (`research/testnet/option_order_17dec.md`). In the web app, option orders stay previews. Browser-tested at 1440×900, 1280×720 and 768 px. |
| AI really works, nothing scripted | **Yes for the live path; with limits.** | Every number on the live path comes from a server call (`/api/sup/eval`, `/api/sup/model`, `/api/paper_order`, `/api/breakeven`). The supervisor itself is deterministic (repricing + LP); the frozen ridge model's verdict is computed per request and can change the main decision. Historical model verdicts in the replays are logged results, not recomputed. |
| Interactive inputs change the result | **Yes.** | Book, budget, BTC move, IV change, hours passed, stress set, quantities, reducible flags, hedge button, break-even inputs. |
| Clear case for Delta from our own numbers | **Yes, with the trade-off shown.** | "Case for Delta" tab: same-end-time policy table, break-even calculator, pilot design, comparison with existing controls. |
| Code repo + 2-page README | **Yes.** | Public: https://github.com/arykv/delta-sentinel (team-internal prep notes excluded). `README.md` is about 2 pages. |
| No exposed credentials | **Yes.** | No keys in the repo or its history (scanned before each push). The Demo key lives only on the team laptop in a 0600 file or environment variables, is never logged or returned, and the hosted copy has none. `.gitignore` excludes ledgers, logs and caches. |
| No dependency on local files | **Partly.** | The hosted copy bundles `data/*.json`, the replays, the recorded quotes and the forward test. Its quotes are the bundled recording while it is under 15 min old, then Delta's public tickers read directly, and their age is shown. |

## 2. Feature status
| Feature | Status |
|---|---|
| Portfolio supervisor: admission sizing of a bot order against the whole book | Implemented and tested · **experimental** |
| Stress re-check on every BTC, IV and time move, and every 60 s on the live book while the tab is open | Implemented and tested · experimental |
| Reduce-only proposals (LP; fewest contracts, then cheapest; contract increments) | Implemented and tested · experimental |
| Hedge / offset detection ("closing this raises stress") | Implemented and tested |
| Stress grid, BTC −20…+20% × IV −10…+40 pts | Implemented and tested · a finite tested set, not a bound |
| Rules-only vs rules+model view | Implemented, browser-checked |
| Break-even calculator for Delta | Implemented and tested · the retention inputs are **hypothetical** |
| 90-day pilot design | **Hypothetical** (a proposal) |
| Pre-order gate: duplicate, tampered, stale, reversing alerts; reduce-only split | Implemented and tested (`tests/test_gate_strategy.py`, plus the gate's order plans in `tests/test_delta_testnet.py`) |
| Testnet place / resize / cancel | **Verified on Delta testnet** (BTCUSD perpetual order 2182418438, 17 Dec). One option order from the laptop script, 17 Dec: strangle cut 50 → 48 contracts a leg; call 2182448417 filled 48 @ 405, put 2182448418 cancelled unfilled (`research/testnet/option_order_17dec.md`). In the web app, option orders are previews |
| Testnet hedge (BTCUSD perpetual) | Implemented; tested only against a signature-checking mock |
| Pre-trade check API, `POST /api/v1/precheck` (fail closed; budget rule only) | Implemented and tested (11 tests). Load test on the team laptop, one process, 17 Dec, with the health layer and hedge search on: p50 14.0 ms, p95 40.8 ms, 59 checks/s; four clients at once: p50 52.5 ms, p95 121.0 ms, 66.6 checks/s (`research/audit2/out/precheck_load.json`, `docs/PRECHECK_API.md`). An earlier run, before those two layers: p50 13.1 ms, p95 18.7 ms, about 80 checks/s. Scaling test, same laptop (18 cores, load average 19 at the start and up to 63 during the run, mostly other jobs), two 10 s runs each: 1 / 2 / 4 server processes over HTTP answered 48.7–72.9 / 98.5–117.8 / 200.4–204.5 checks/s with 0 errors; 1 / 2 / 4 / 8 worker processes calling the check directly gave 80.1–93.5 / 146.1–181.6 / 252.8–259.1 / 383.3–494.7 checks/s. It scales with processes (not threads), less than linearly on this busy laptop (`research/audit2/out/precheck_scaling.json`) |
| Live book re-checked every 60 s on screen (trader edits kept) | Implemented, browser-checked |
| Health-lock event study (pre-registered, 7,816 out-of-sample hours) | **Historical**. Calibrated (1.2% of hours), next 24 h 1.18x as volatile (CI 1.01–1.33), but no better than a big-candle rule and no early warning (`research/audit2/out/health_event_study.md`) |
| Order-flow study: per-bot vs hard limit vs Sentinel (pre-registered, 12 weeks) | **Historical replay**. +22% BTC and +16% fees ($70) vs a hard limit, 0 orders over budget; but most hours over budget (1,042 of 2,017) with entry checks alone. Post-hoc follow-up with hourly reduce-only fixes: 405 hours over budget (hard limit 496), drawdown −24.7% (hard limit −32.5%), +27% BTC vs the hard limit; 396 fixes cost the trader $289 (`research/audit2/out/admission_flow.md`) |
| 12-week policy comparison | **Historical replay** |
| Pre-registered forward test, 16–31 Dec | Running. The first decision was missed (laptop asleep) and is logged as missed. No decisions yet. |
| Counterfactual "with vs without" | Partly built: each alternative shows stress before and after and its cost. Opportunity cost is not computed. |
| Network-loss recovery | Partly built: historical books work offline, on the live book, quotes over 30 minutes old make the server hold new orders (HOLD, 0 BTC; reduce-only fixes are flagged as computed on stale prices) until fresh quotes are loaded, and the UI shows an error panel when the server is unreachable. Not tested by pulling the network. |

## 3. Account results, same end time for every policy
The test: one continuous $40,000 account, two option bots (a 3-day straddle and a 7-day strangle, $20k each), from
17 Sep to **10 Dec 2026 00:00 UTC**. Fills come one hour after the signal, with 1.5% cost per fill. Delta fees use
Delta's published option fee fields: taker 0.01% of notional, capped at 3.5% of premium, as Delta India's product API
returned on 15 Dec (`data/fee_source.json`). Its fee page lists 0.03% before discount; at that rate the fees would be
higher (not computed here).

| Policy | End equity | Return | Max DD | Trades | Delta fees | Option notional |
|---|---|---|---|---|---|---|
| A · no control | $21,173.52 | **−47.07%** | −62.71% | 46 | $702.01 | $7.03M |
| B · per-bot stops | $33,079.62 | −17.30% | −30.35% | 34 | $681.69 | $6.83M |
| C · v2 (rules) | $30,392.34 | −24.02% | −28.70% | 22 | $328.15 | $3.28M |
| D · fixed 0.22 BTC | $33,296.16 | −16.76% | −18.46% | 43 | $158.45 | $1.59M |
| **E · v3 (rules + model)** | **$38,216.30** | **−4.46%** | **−11.18%** | 8 | $97.23 | $1.06M |
| F · vol targeting | $37,535.97 | −6.16% | −19.54% | 34 | $580.67 | $5.82M |
| H · fixed 0.05 BTC | $39,686.80 | −0.78% | −1.63% | 34 | $34.09 | $0.34M |

- **v3's −4.46% leans on the health lock:** new risk was locked in 59% of hours (`research/audit/out/modes_E_v3_tqe.json`),
  because the replay re-arms the lock only at week boundaries (`research/audit/engine.py`). In the v1 study, re-arming
  after 24 healthy hours cut the gain over stops from +1.9 to +1.0 pp a week (`RESULTS.md`); v3 has not been re-run
  that way.
- **The audit's correction:** A previously ran 36 hours longer than the others and showed −42.3%. At the common end it
  is −47.07%, and it still holds one straddle there.
- **v3 compared with A:** v3 ends **$17,042.78** ahead and pays **$604.78** less in fees to Delta (−86%). Its option
  notional is 85% lower.
- **HEDGE instead of shrinking (post-hoc what-if, designed 17 Dec):** on the admission study's 38 requests (19 REDUCE/BLOCK,
  15 with a wing hedge), option notional is $6,485,969.73 with HEDGE vs $5,933,638.36 unmanaged (+9.31%) and
  $4,161,659.35 with REDUCE (−29.86%); Delta's entry fees $538.33 vs $580.80 unmanaged (−7.31%) and $415.60 with
  REDUCE. Worst loss after hedge at most $2,999.72 against $3,000. Entry legs only, path not re-simulated, wings at
  Black-Scholes model prices (`research/audit2/hedge_volume.py`, `research/audit2/out/hedge_volume.md`).
- **The earlier +9.06% / +9.1% headline is retracted.** It was the sum of 12 separate one-week runs, and a week's
  open trades were marked at the week's end and dropped. Two later v3 losses fell outside. On the dashboard, and at
  each place it appears in the public docs (`README.md`, `RESULTS.md`, `STUDY_V3.md`), it is now marked as retracted.

## 4. Is v3 better than just trading small? No evidence that it is.
Earlier docs called H (0.05 BTC) "v3's exposure", which was wrong. 0.05 BTC is v3's average size per entry *request*
(6.9 BTC over 137 requests, 128 of them sized at zero). Over all hours v3 held 4.51 times H's BTC, 3.50 times its
stress and 4.38 times its notional. Fixed sizes matched to v3 on one measure each:

| Matched on | Size | Return | Max DD | v3 minus this |
|---|---|---|---|---|
| BTC held | 0.225 | −3.92% | −7.51% | −$216 |
| Stress | 0.175 | −3.05% | −5.89% | −$564 |
| Notional | 0.219 | −3.82% | −7.32% | −$257 |

None of these differences is statistically significant. Random skipping at v3's rate matched or beat v3 in 17% of 200
trials, and in 33% when the skips were matched within each volatility regime. Random picks from the same 51
opportunities did as well 13% of the time. **v3's protection came from trading less, not from picking trades.**

The placebo figures differ because the tests differ:

| Test | Sample | End | Trials | Matched or beat v3 | Source |
|---|---|---|---|---|---|
| v2 skipping at random at v3's rate, one continuous account | v3's 49 model checks | 10 Dec 00:00 UTC (84 days) | 200 | 17% | `research/audit/out/abstention.json` (P1) |
| Same, a skip rate per bot | same | same | 200 | 13.5% | same (P2) |
| Same, skips matched within each volatility (RV7) tercile | same | same | 200 | 32.5% (33% above) | same (P3) |
| 9 random picks from v3's 51 opportunities, each trade run to settlement or stop | 51 decisions | each trade's settlement | 20,000 draws | 12.9% | `data/study_v3_report.json`, `report_v3.py` |
| v2 skipping at random at v3's rate (79.6%), weekly method | 12 one-week runs | each week's end (open trades cut) | 300 | 5 of 300 (1.7%) | `data/study_v3_controls.json` |

The Trade quality tab shows the last two (13% and 5 of 300); the weekly one inherits the week-end cut. The 200-trial
figures are not on the dashboard.

## 5. The forecast (the "AI" in v3)
| Test | Ridge forecast | Benchmark | Reduction | 95% CI of the loss difference |
|---|---|---|---|---|
| Validation slice, 72 h (n = 237) | QLIKE 0.396 | EWMA 0.682 | 41.9% | −0.098 to 0.971 (includes 0) |
| Validation slice, 168 h | 0.325 | EWMA 0.716 | 54.6% | includes 0 |
| 12-week decisions (n = 53) | 0.235 | implied vol 0.291 | 19.2% | −0.069 to 0.252 (includes 0) |

- **The validation slice is not an untouched test.** It also picked ridge over EWMA, it had no gap to the training
  targets (11 overlapping), and the frozen model was then refit on it.
- **In the 12 weeks the forecast beat implied vol on only 45.3% of decisions.** Its lower average comes from a minority
  of cases.
- **A better forecast did not mean better trades.** Expected P&L had a −0.07 correlation with what trades made. We
  claim no trading edge.
- **QLIKE, plainly:** for each forecast, x = actual variance ÷ forecast variance, and the loss is x − ln x − 1. The loss
  is 0 when the forecast is exact, and it punishes under-forecast risk more than over-forecast risk.
- **Did the stress number bound real losses? Usually; it failed in the crash (pre-registered, `research/audit2/stress_coverage.py`).** In every hour the continuous v3 run held options (475 hours, 8 trades, 28 Sep–3 Dec, 0 skipped), the frozen book's real loss over the next 24 h, from Delta's recorded marks, stayed within Sentinel's stress estimate in 94.53% of hours (95% CI 86.02–100%, day blocks); over 4 h, 98.95% (96.55–100%). All 26 breaches at 24 h are one episode (windows starting 2 Dec 08:00–3 Dec 09:00 UTC; at the worst hour BTC fell 14.33% and the legs' IVs rose 79.60–107.76 pts), with losses of up to 4.888 times the estimate. With BTC inside ±5% and no leg's IV up more than 10 pts there were 0 breaches. The unmanaged book (2,026 hours, 46 trades): 95.90% (92.98–98.43%) at 24 h, 83 breaches in 8 episodes, every one with BTC beyond ±5%. Stops are ignored (the book is frozen), and the stress set is a two-point shock with no stated probability, so there is no nominal target (`research/audit2/out/stress_coverage.json`).
- **Can a learned shock replace the fixed ±5%? Not yet: our pre-registered test FAILED (`research/audit2/adaptive_stress.md`).**
  A linear quantile model of the next-24 h BTC move (99th percentile, six candle features, fitted on 30 Oct 2025–12 Aug 2026,
  tested on 2,919 held-out hours to 13 Dec 2026) covered 95.72% of hours vs 91.09% for the fixed 5%, and 91.10% vs 68.49%
  in the top-10% volatility hours, but its average shock was 6.60%, above the pre-registered 5.00% (and 5.50%) width bar.
  Not wired into decisions. It reacts after a crash starts (2–3 Dec: 1 of 26 hours covered).

## 6. What is genuinely out of sample
- **Model parameters:** every training target ends before 17 Sep 2026, so the 12-week forecast scores use parameters
  fitted earlier.
- **Design:** v3's rules were designed *after* the 12 weeks were known. The 12-week result is therefore retrospective,
  not blind.
- **Earlier windows (U1 and U2) cannot be used as clean tests.** U1 would use parameters fitted on later data. U2
  contains the model's whole training span. A point-in-time refit is written up as a proposal only and has not been
  run.
- **The only blind test is the pre-registered forward test** (frozen at commit 6c6995b, a team-repository commit; the
  SHA-256 of the frozen files is in `FORWARD_PREREG.md`; 16–31 Dec). It has no
  decisions yet.

## 7. Why the portfolio supervisor exists
v3 checked risk only when it admitted a trade. In the continuous run it then sat **above its $3,000 budget for 119
hours**, with a peak of **$5,664 (189%)** on 30 Oct 10:00 UTC. (Source: `research/audit2/hours_over_budget.py`, which reads the audit's hourly stress path; the 563 h shown on the Evidence tab is the older v1 gate in one-week runs.) The supervisor's "30 Oct" book reprices that hour:

- **Stress:** $5,663.65 (the audit logged $5,663.6).
- **Data flag:** one put's mark (1,813.94) sits below its intrinsic value (1,845.73), so its implied vol cannot be
  solved. v3 silently priced that leg at 30% vol. The supervisor flags it as "degraded input".
- **Fix at a $3,000 budget:** close 0.688 BTC, all of it the straddle's put except one 0.001 BTC contract of the
  strangle's put, for about $24, which brings stress to $2,993. The
  strangle alone cannot fix it, and the proportional cut needs twice as many contracts.

The supervisor is new, paper-only and has **no historical performance validation**. It shows what a
continuous check would have flagged and proposed. It does not show that the account would have made more money.

## 7a. Known defects in frozen v3 (kept unchanged on purpose)
The frozen v3 and its forward test must not change, so these defects stay. Each is listed with its evidence in
`SENTINEL_INDEPENDENT_AUDIT_HANDOVER.md` §4.4 (team-internal, not in the public repo); the code is `tqe.py`.
- **T1:** the model is trained on one BTC price series and scored on another.
- **T2:** its stop rule differs from the study's.
- **T3:** it is always assessed at a size of 1 BTC.
- **T4:** its 180-day sampling pool was clipped at the start.
- **T5:** the cache key omits spot. This could only matter on the live dashboard, and only if the marks repeat within
  an hour.
- **T6:** it uses a fixed 1.5% cost.
- **The silent 30% IV fallback:** the new supervisor keeps the 30% value, so its numbers reproduce the study, but
  never silently: every response carries a flag for that leg ("implied vol not solvable … treat this leg's stress as
  approximate").

## 8. Reproduce
```
.venv/bin/python -m unittest discover -s tests          # 210 tests
.venv/bin/python research/audit2/build_evidence.py      # rebuilds data/corrected_evidence.json
.venv/bin/python build_supervisor_presets.py            # rebuilds the 3 historical books; prints logged vs recomputed stress
```
Measured locally on 17 Dec:
- A supervisor evaluation takes a median of 11–12 ms of in-process compute (27 Oct book 10.9 ms, 30 Oct book 12.3 ms; 25 runs each, 90th percentile up to 20.5 ms; re-timed 17 Dec 16:12 IST on the team laptop with other jobs running). The earlier 51–75 ms was measured before the 17 Dec speed-up. The How it works tab times one live check each time it opens.
- The page is one HTML file (about 200 KB on 17 Dec). On the team laptop, once the server is warm, the page and `/api/sup/presets` return in under 10 ms. The first presets call after a cold start took about 1.6 s on a fresh clone (Priyam's check, 17 Dec). The footer shows which public commit is live.
- The hosted copy took 0.5 s for the page from this laptop.
