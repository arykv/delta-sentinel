# Admission flow: per-bot vs hard limit vs Sentinel

$40k, two bots, $3,000 budget, BTC +/-5% with IV +10 pts.

| | P1 per-bot | P2 hard limit | P3 Sentinel |
|---|---|---|---|
| Requests (1 BTC each) | 38 | 72 | 38 |
| Full / partly / rejected | 28 / 0 / 10 | 22 / 0 / 50 | 19 / 15 / 4 |
| BTC admitted | 28.000 | 22.000 | 26.928 |
| Option notional | $6,214,662 | $4,530,156 | $5,133,773 |
| Delta fees | $614 | $442 | $512 |
| Orders admitted over budget | 17 | 0 | 0 |
| Hours over budget (of 2,017) | 808 | 496 | 1042 |
| Hours over $4,500 (post hoc) | 625 | 0 | 61 |
| Final equity | $25,942 | $29,048 | $35,638 |
| Max drawdown | -47.0% | -32.5% | -29.9% |
| Margin calls | 0 | 0 | 0 |

**Verdict.** On Delta's recorded BTC option marks (17 Sep - 10 Dec 2026, one $40,000 account, two option-selling bots, simulated fills), sizing each order down to fit a $3,000 whole-account stress budget kept materially more trading than rejecting orders that breach it: 26.928 vs 22.000 BTC admitted (+22%) and $512 vs $442 in Delta fees (+16%), with 1042 vs 496 hours over budget; checking each bot alone (the status quo) let 17 orders through that left the account over budget at entry, and it spent 808 of 2017 hours over budget.

**Limits.** One 12-week window, one account, two bots; simulated fills at recorded marks with the audit's 1.5% cost; budget checked at entry only.

## Post hoc, added after seeing P1-P3: P4 = P3 + hourly reduce-only fixes

Over budget at an hour's close: supervisor.proposals' recommended cut, filled one hour later at mark + 1.5% (the engine's stop-exit cost).

| | P2 hard limit | P3 Sentinel | P4 Sentinel + fixes |
|---|---|---|---|
| Requests (1 BTC each) | 72 | 38 | 38 |
| Full / partly / rejected | 22 / 0 / 50 | 19 / 15 / 4 | 19 / 17 / 2 |
| BTC admitted | 22.000 | 26.928 | 27.867 |
| Option notional | $4,530,156 | $5,133,773 | $6,010,396 |
| Delta fees | $442 | $512 | $593 |
| Orders admitted over budget | 0 | 0 | 0 |
| Hours over budget (of 2,017) | 496 | 1042 | 405 |
| Hours over $4,500 | 0 | 61 | 0 |
| Final equity | $29,048 | $35,638 | $33,818 |
| Max drawdown | -32.5% | -29.9% | -24.7% |
| Stops / margin calls | 9 / 0 | 8 / 0 | 8 / 0 |
| Reduce-only fixes applied | - | - | 396 |
| BTC closed by fixes | - | - | 11.096 |
| Cost of fixes (1.5% + fees) | - | - | $289 |

**Post-hoc verdict.** Post hoc (designed after P1-P3 were seen): adding Sentinel's hourly reduce-only fixes to its size-down admission (P4) cut hours over budget from 1042 (P3) to 405 (P2: 496), using 396 fixes that closed 11.096 BTC for $289 in spread and fees, while admitting 27.867 BTC and earning Delta $593 (P3 26.928 BTC, $512; P2 22.000 BTC, $442); final equity $33,818 vs $35,638 (P3) and $29,048 (P2).

**Ordering (descriptive).** In P3, 9 strangle requests came right after a same-bar straddle order; 5 got under 0.1 BTC (4 partial, 1 rejected), and 5 of those would have got at least 0.1 BTC if checked first.
