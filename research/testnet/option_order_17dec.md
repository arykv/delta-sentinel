# Delta India testnet: Sentinel-sized option order, post-only, cancel after 60 s (17 Dec 2026, 16:39 IST)

Aryan approved this in chat: "send Sentinel's reduced-size option order to Delta testnet (post-only, cancels after
60 s)". Demo account only (`cdn-ind.testnet.deltaex.org`); no real money. The key is the same Demo-account key as this
morning's test ("TechFestIITBOMBAY"), loaded by `server.testnet_creds()` from the owner-only `~/.sentinel/testnet.env`.
It was never printed, logged or written. Script: `research/testnet/option_order.py` (dry run, then `--send` once).

## Inputs (read from the testnet when the order was sent, 11:09:25 UTC)

| Item | Value |
|---|---|
| BTCUSD mark / spot | 45,659.99625804 / 45,678.2 |
| Expiry | 19 Dec 2026 12:00 UTC (48.84 h away). The 18 Dec expiry was skipped: its nearest testnet strikes are C 52,000 and P 53,000, nowhere near mark ±3%. |
| Call (sell) | C-BTC-46800-191226 (product 215910); target strike 47,029.8; mark 403.68436653, bid 395, ask 405, mark IV 0.61044781 |
| Put (sell) | P-BTC-44200-191226 (product 215841); target strike 44,290.2; mark 403.11756489, bid 405, ask 415, mark IV 0.72891019 |
| Book | GET /v2/positions/margined: no open position, so the book was empty |
| Request | sell the strangle, 0.050 BTC (50 contracts per leg at 0.001 BTC per contract); budget $50; stress set: v3 admission (BTC -5% and +5%, each with IV +10 pts); S0 45,703.6 (the option tickers' spot) |

## Sentinel's decision

**REDUCE 0.050 → 0.048 BTC (48 contracts per leg).**

| | |
|---|---|
| P&L per 1 BTC of the strangle | BTC -5%, IV +10 pts: -795.42; BTC +5%, IV +10 pts: -1,022.36 |
| Stress at the full 0.050 BTC | $51.12 (over the $50 budget) |
| Stress at 0.048 BTC | $49.07 |
| Other options Sentinel listed (not taken) | keep 0.050 and go long 0.001 BTC of the BTCUSD perpetual (stress $48.83); keep 0.050 and buy wings 5% out, 49,000 C / 42,000 P (stress $26.48) |

The dry run 18 s earlier, on the quotes then, gave REDUCE to 0.049 BTC: stress $50.65 at full size, $49.64 at 0.049.
The send run took a new quote read, and Sentinel's size on those quotes (0.048) is the size that was sent.

## Orders sent (one per leg, post-only sell limits; limit = max(best ask, mark) rounded up to the 0.5 tick)

| Leg | client_order_id | Delta id | Sent | At placement | After 60 s | Cancel | Final |
|---|---|---|---|---|---|---|---|
| Call | snt_opt_1797505765_c | 2182448417 | sell 48 @ 405, post_only | `open`, unfilled 48 | `closed`, unfilled 0, average fill 405 | not needed (filled) | **filled: sold 48 @ 405** |
| Put | snt_opt_1797505765_p | 2182448418 | sell 48 @ 415, post_only | `open`, unfilled 48 | `open`, unfilled 48 | ok: `cancelled` | cancelled, nothing filled |

Both orders rested on the book when they were placed (state `open`, nothing filled). The call was then filled in full,
at 405, during the 60 s wait. As instructed, nothing was done to close it. Delta's order echo has no `post_only` field,
so the echo cannot show whether Delta applied the flag. The signed request body carried `"post_only": true`, and
neither order filled on arrival.

## Before / after

| | Before | After |
|---|---|---|
| Open orders (all products) | none | none (re-checked separately afterwards: none) |
| Position | none | **short 48 C-BTC-46800-191226** (size -48), entry 405, margin 41.387088, realized P&L 0 |
| Demo wallet (USD) | balance 100, available 100, net equity 100 | balance 119.20692191, available 77.549875033616, net equity 98.56692191, position margin 41.387088, blocked margin 41.657046876384, commission 0.269958876384 |

The short call stays open on the demo account. It expires on 19 Dec 2026 at 12:00 UTC unless it is closed by hand.
