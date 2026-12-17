# Sentinel v2: two design fixes (16 Dec 2026)

Run: `.venv/bin/python study_v2.py` → `data/study_v2.json`. The frozen study (`study.py` policies, `data/study.json`)
is unchanged: re-running B_stops and C_sentinel reproduces every week exactly (checked by the script).

## The fixes (no tunable parameter in either)
1. **Fair budget sharing.** When two bots ask at the same bar, they get one common scale so their joint stress fits the
   budget. Before, the bot checked first could take the whole budget.
2. **Position-scaled stops.** A 0.6 BTC position now stops at the same adverse BTC move as a 1 BTC position. Before,
   the stop was a fixed 10% of the $20k sleeve, so a smaller position stopped later. That caused the crash-window loss.

## How to read the numbers
- **Order sensitivity is a structural property, not a performance claim.** Reversing the bot order changed a week's
  result by up to **4.59 pp** under v1. Under v2 the change is **0.00**.
- **Every return number below is post-hoc and in-sample.** We found both flaws by looking at these weeks, so an
  improvement here is expected and is **not evidence** that v2 is better.
- **The only fresh data is 10 Dec 12:00 – 13 Dec 20:00 UTC (3.3 days), which no design decision used.** All five
  policies made **+8.2%** there (calm market, no stop fired), so it tests nothing yet.

| Crash window 28 Nov – 9 Dec | Return | Max drawdown |
|---|---|---|
| Per-bot stops | −10.6% | −13.9% |
| Sentinel v1 (frozen) | −14.8% | −17.5% |
| Sentinel v2 | **−8.7%** | **−11.6%** |

| 12 weeks, 17 Sep – 10 Dec (post-hoc) | Mean week | Worst week | Worst max DD | Worst 24 h | ES10% daily |
|---|---|---|---|---|---|
| Per-bot stops | −2.7% | −16.8% | −18.4% | −18.4% | −8.9% |
| Sentinel v1 (frozen) | −0.84% | −12.8% | −13.4% | −9.2% | −4.6% |
| v1 + fair sharing only | −0.93% | −11.8% | −11.8% | −10.7% | −4.3% |
| v1 + scaled stops only | −0.58% | −9.6% | −10.0% | −9.2% | −4.1% |
| **Sentinel v2 (both)** | **−0.66%** | **−9.5%** | **−10.0%** | **−9.3%** | **−3.8%** |

v2 vs v1 per week: +0.18 pp on average; better in 3 weeks, worse in 5, the same in 4.

## What to say
"Our frozen study showed two design flaws, and we published both. We fixed them without adding any parameter. Bot
order no longer matters, and that is a provable property. The crash-window number improved, but we found the flaw
there, so we don't count that as evidence. The real test is new weeks, and the first 3 days after our study were
calm."
