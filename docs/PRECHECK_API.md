# Pre-trade check API, v1

The one call an algo platform (Delta's Algo Marketplace) would make before a bot's new order goes to Delta's
order API. Code: `precheck.py`, route in `server.py`, tests in `tests/test_precheck.py`.

## Call

`POST /api/v1/precheck` with `Content-Type: application/json`:

```json
{
  "positions": [{"id": "C-BTC-...", "bot": "Strangle 7d", "type": "option", "kind": "C", "K": 116000,
                 "settle": 1793260800, "qty": -1.0, "mark": 412.5, "bid": 405, "ask": 420, "sym": "C-BTC-..."}],
  "S0": 113420.5, "t0": 1793102400, "budget": 3000,
  "order": {"bot": "Straddle 3d", "qty": 1.0,
            "legs": [{"kind": "C", "K": 113000, "settle": 1793347200, "mark": 1060, "bid": 1040, "ask": 1080,
                      "sym": "C-BTC-...", "side": "sell"}]},
  "quotes_max_age_s": 1800
}
```

- `positions`: every open leg of every bot in the account (options and BTCUSD perpetuals), signed size in BTC.
- `S0`, `t0`: BTC mark and the time of the quotes the marks come from.
- `budget`: the trader's stress budget in USD (the most the whole account may lose in any stress scenario).
- `order`: the new order a bot wants to send, 1 to 4 legs.
- `stress` (optional): `{"set": "admission"}` (default: BTC -5% and +5%, each with implied vol +10 pts),
  `"grid"` or `"custom"` with `dS_pct`, `dv_pts`.
- `quotes_max_age_s` (optional): if the quotes are older than this, the answer is HOLD.

## Answer (HTTP 200)

```json
{"api": "sentinel.precheck.v1", "decision": "REDUCE", "requested_btc": 1.0, "allowed_btc": 0.931,
 "budget_usd": 3000.0, "stress_before_usd": 1166.31, "stress_if_full_usd": 3163.34,
 "stress_if_allowed_usd": 2998.31, "order_alone_usd": 2621.98, "worst_scenario": "BTC -5%, IV +10 pts",
 "reason": "Alone, this order would lose $2,622 ... The largest size that fits is 0.931 BTC (whole 0.001 BTC contracts). Or hedge instead of shrinking: ...",
 "flags": [], "reasons": ["OVER_BUDGET"],
 "layers": {"budget_rule": "checked", "market_health_lock": "checked", "ai_trade_quality": "not in v1"},
 "fail_mode": "closed for new risk: on a timeout, an error or HTTP 400, send nothing new",
 "market_health": {"status": "checked", "health": 91.6, "driver": "vol_ratio", "locked": false,
                   "lock_rule": "locks below 40; lifts by itself 24 h after the last hour below 40",
                   "bar": 1797364800, "computed_utc": 1797505449},
 "hedge": {"wings": {"size_btc": 1.0, "width_pct": 5.0, "stress_after_usd": 2241.55, "premium_usd": 144.34,
                     "legs": [{"side": "buy", "kind": "C", "K": 83500.0, "settle": 1793361600, "qty_btc": 1.0, "model_price_usd": 112.15},
                              {"side": "buy", "kind": "P", "K": 75500.0, "settle": 1793361600, "qty_btc": 1.0, "model_price_usd": 32.19}],
                     "prices": "Black-Scholes model prices at the sold leg's own implied vol (no smile), nearest 500 strike: check them against the live ask before sending"},
           "note": "An alternative to shrinking: ..."},
 "compute_ms": 24.1}
```

(The real answer for the 27 Oct 2026 12:00 UTC book in `data/supervisor_presets.json`. The `market_health` block is
what the server's live lookup returned for the 15 Dec 2026 20:00 UTC bar, computed from the candles already in
`data/raw` with the network blocked; a running server shows the current hour's reading. The book is historical and the
health reading is not from the same day: the two are shown together only to show the fields.)

| decision | meaning | the platform sends |
|---|---|---|
| APPROVE | the full order fits the budget, and the health lock is off | the order as asked |
| REDUCE | only part fits | `allowed_btc` (whole 0.001 BTC contracts) |
| BLOCK | nothing fits, or the market-health lock is on and the order adds risk | nothing new |
| HOLD | quotes too old to price the risk | nothing new until quotes refresh |

`reasons` lists machine-readable codes for every cut, most binding first; it is empty when the full order is approved.

| code | when |
|---|---|
| `MARKET_HEALTH_LOCK` | the lock is on and the full order raises the book's stress: BLOCK, with `decision_if_unlocked` and `allowed_if_unlocked` (what the budget rule alone allows) |
| `OVER_BUDGET` | the budget rule allows less than the requested size (REDUCE or BLOCK) |
| `STALE_QUOTES` | quotes older than `quotes_max_age_s`: HOLD |
| `STALE_SIGNAL` | `signal_ts` too old or in the future: BLOCK, nothing else runs |
| `BAD_REQUEST` | HTTP 400 (malformed request, or the id store is full) |
| `SIGNAL_ID_CONFLICT` | HTTP 409 (same `signal_id`, different body) |
| `UNAUTHORIZED` | HTTP 401: the server was started with `SENTINEL_PRECHECK_KEY` and the `X-Sentinel-Key` header is missing or wrong (BLOCK). The hosted demo requires the public demo key `sentinel-demo-2026`; a local server started without the variable asks for none |

`hedge` appears when the order does not fit in full and the supervisor finds a hedge that keeps more size within budget:
`wings` (for every option the order sells, buy the same kind 1.5 to 5% further out) and, when the loss is one-sided,
`perp` (a BTCUSD perpetual). Wing prices are **Black-Scholes model prices** at the sold leg's implied vol, not quotes:
check them against the live ask. The decision itself stays the budget rule's; `hedge` is an alternative, and it is
left out when the lock blocks (nothing new may be sent).

## Retries, duplicates and stale signals (optional fields)
| Field | What it does |
|---|---|
| `signal_id` (string, 1–128 chars) | The same id with the same body returns the stored answer, marked `"replayed": true`, without recomputing. The same id with a different body (for example a bigger size) returns **HTTP 409** with `decision: BLOCK`, so a retry can never be decided twice or swapped for another order. |
| `signal_ts` (unix seconds) | A signal older than `max_signal_age_s` (default 30, from 1 to 300), or more than 60 s in the future, gets `decision: BLOCK`, `allowed_btc: 0` and the flag `stale_signal`; the budget rule is not run. |

The id store lives in one server process. Ids are kept 24 h and never evicted early: at 10,000 ids new ones are refused
(HTTP 400, BLOCK) until old ones expire, so flooding cannot make an id be decided twice. Send `signal_ts` as well, so an
id replayed after 24 h is refused as stale. Answers that allow nothing (BLOCK, HOLD, stale, health lock) are not
stored, since deciding them again sends nothing. A replay returns the stored answer as it was, including the
`market_health` it was decided under: the health lookup is not called for a replay, and a lock that comes on later is
not applied to an id already answered (the platform may already have sent that order). An id blocked by the lock is
not stored, so it is decided afresh once the lock lifts. This demo endpoint has no caller authentication, so one caller could fill the shared
store; a production deployment would authenticate callers and give each its own store and quota. On the hosted copy each serverless instance has
its own store; a production deployment would keep it in a shared store. Tests: `tests/test_precheck.py`.

## Failure semantics: fail closed for new risk

- A malformed request answers **HTTP 400 with `decision: BLOCK`, `allowed_btc: 0`**, never an implicit approve.
- The caller must treat a timeout or any non-200 the same way: send nothing new.
- Reduce-only orders (closing or shrinking positions) do not go through this call, so Sentinel can never stop a
  trader from getting out.
- **The market-health layer fails open, by choice.** If the health lookup fails (Delta's candle feed unreachable, an
  error in the detector), the layer reads `"unavailable"` and `market_health` carries the error; the answer is the
  budget rule's. A candle-feed outage should not halt every bot's trading, and the budget rule, which needs only what
  the request sends, still fails closed. A failed lookup is retried at most once a minute, not on every call.

## What v1 checks, and what it does not

1. **Budget rule**, every call: reprices every held leg and the new order with Black-Scholes at each leg's own implied
   vol under the stress scenarios, and finds the largest size that keeps the whole account within budget.
2. **Market-health lock**, every call, as a cached hourly lookup. The server computes the same reading as the Portfolio
   tab's live check (`server.live_health` on Delta's hourly BTC mark from `forward.market`) at most once per hourly bar,
   under a lock, and keeps it; every other call reads the cache. Only the first call of a bar waits for it: on the team
   laptop the computation took 1.5 to 3.3 s in four runs (17 Dec 2026, cached candles, other jobs running). If the
   hour's candle is not published yet, the previous bar is used and the lookup runs again after 5 minutes. When the
   lock is on (health below 40 within the last 24 h) and the full order raises the book's stress, the answer is BLOCK
   with `reasons: ["MARKET_HEALTH_LOCK", ...]` and `allowed_if_unlocked`. An order that lowers the book's stress (it
   offsets existing risk) is not blocked by the lock. `GET /api/v1/precheck` shows the cached reading, if any.
   `precheck.precheck(req, health=...)` itself stays pure: the caller injects the reading (or a function returning it).
3. **AI trade-quality check: not in v1.** The volatility forecast and its 10,000 simulated price paths take seconds per
   order, too slow for a pre-trade call. It runs on the Portfolio tab, where it can only lower an answer.

## Measured speed

`research/audit2/precheck_load.py` writes `research/audit2/out/precheck_load.json`. Re-run on 17 Dec 2026 at 11:03 UTC
with the health layer in place, one Python process on the team laptop (Apple Silicon, other jobs running), localhost
round trips on the 27 Oct book. The health reading comes from the server's hourly cache, filled once by the script from
a fixed unlocked reading (no network), so these numbers are the per-call path, not the once-per-bar computation:

| | p50 | p95 | p99 | throughput |
|---|---|---|---|---|
| one client, 300 calls | 14.0 ms | 40.8 ms | 69.2 ms | 59 checks/s |
| four clients at once, 400 calls | 52.5 ms | 121.0 ms | 167.4 ms | 67 checks/s |

The run before the health layer and the hedge (17 Dec, 07:29 UTC) measured one client p50 13.1 ms, p95 18.7 ms, 80
checks/s. The two runs differ in code and in what else the laptop was doing, so the difference is not attributed to
either.

Scaling (measured on the code before the health layer and the hedge, budget rule only). Four clients on one process add no throughput: one CPython process runs Python on one core at a time (the GIL), so
extra threads only queue. More processes do add throughput. `research/audit2/precheck_scaling.py` writes
`research/audit2/out/precheck_scaling.json`: same laptop and book, 17 Dec, two 10 s runs per setting, a unique
`signal_id` per request (no replays), load average 19 at the start and up to 63 during the run (18 cores, other
jobs running). Checks per second:

| processes | 1 | 2 | 4 | 8 |
|---|---|---|---|---|
| copies of `server.py` over HTTP, 4 clients per copy, round-robin (0 errors) | 48.7–72.9 | 98.5–117.8 | 200.4–204.5 | not run |
| worker processes calling `precheck.precheck()` directly | 80.1–93.5 | 146.1–181.6 | 252.8–259.1 | 383.3–494.7 |

Growth is less than linear on this busy laptop: per-call CPU time stayed 7.35–10.47 ms, but with more processes the
workers waited longer for a core (per-call p95 21.62–25.22 ms with one worker, 43.53–63.07 ms with eight). Over HTTP
with four copies, p50 was 56.55–59.08 ms and p95 200.89–201.08 ms per round trip. A dedicated server was not measured.
Before 17 Dec the same check took about 120 ms; the normal CDF was the bottleneck (SciPy's per-call overhead) and is
now computed with `math.erfc`, giving the same values to within about 2e-16.
