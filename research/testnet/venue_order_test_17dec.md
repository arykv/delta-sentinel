# Delta India testnet: place, resize, cancel (17 Dec 2026, 11:37 IST, from the venue)

Aryan approved this test order. Demo account only (`cdn-ind.testnet.deltaex.org`); no real money.
Key: Aryan's own Demo-account key "TechFestIITBOMBAY" (Read Data, Account, Trading); the venue IP was added to its
trusted IPs first. Sent through Sentinel's own endpoints (`/api/alert` → `/api/testnet/confirm` → `/resize` → `/cancel`).

| Step | Result from Delta |
|---|---|
| Before | logged in; position 0; no open orders; BTCUSD mark 45,037.3; demo wallet USD 100 |
| Gate (budget $50) | `allowed` → plan `place`: buy 2 contracts, `limit_order` at 44,587.0 (1% below mark), not reduce-only |
| Confirm | sent 1 order: id 2182418438, state `open`, size 2, unfilled 2; position still 0 |
| Resize to 1 | ok: size 1, unfilled 1, state `open` |
| Cancel | ok: state `cancelled` |
| After | position 0; no open orders; demo wallet USD 100 (unchanged) |

The gate also blocked over-budget orders earlier the same day (buy 30 → "projected stress loss $67 > budget $50";
sell 40 → "$90 > $50"), with no plan and nothing sent. The key is never printed, logged or returned.
