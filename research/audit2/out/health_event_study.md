# Does the lock come before bigger moves?

Health was refit every 30 days on the prior 90 days only (thresholds fixed in advance), so all 7816 hours (2026-01-21 to 2026-12-13) are out-of-sample.

Hour | Hours (runs) | Next-24h vol vs normal | 3% move, 24 h
---|---|---|---
Normal, 70+ | 7406 (221) | 1.00x | 25%
Watch, 40-70 | 316 (206) | 1.16x | 35%
Lock, under 40 | 94 (61) | 1.18x | 40%
Big candle, 3x+ vol | 148 (135) | 1.25x | 42%
Lock, no big candle | 52 (28) | 1.13x | 42%

**Verdict:** After a lock hour (health < 40) the next 24 h were 1.18 times as volatile as after a normal hour, each measured against its own trailing 72-h volatility (95% CI 1.01 to 1.33); a plain big-candle rule scored 1.25 (1.16 to 1.35) and lock hours with no big candle scored 1.13 (0.95 to 1.28), so there is no reliable evidence that the lock adds anything beyond a plain big-candle rule.

**Early warning:** of 225 big moves starting in a normal hour, 48% had a lock or watch hour in the prior 24 h; chance is 48%. Lock plus watch costs 5.2% of hours.

**Limits:** one asset, ~13 months; overlapping 24-h windows (7-day-block bootstrap: 1.01 to 1.33); the lock's 3%-move gap is not significant (-1 to +31 points); volatility clusters, so any big-move detector looks somewhat predictive, hence the big-candle baseline.
