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
 "reason": "Alone, this order would lose $2,622 ... The largest size that fits is 0.931 BTC (whole 0.001 BTC contracts).",
 "flags": [], "layers": {"budget_rule": "checked", "market_health_lock": "not in v1", "ai_trade_quality": "not in v1"},
 "fail_mode": "closed for new risk: on a timeout, an error or HTTP 400, send nothing new", "compute_ms": 10.6}
```

(This is the real answer for the 27 Oct 2026 12:00 UTC book in `data/supervisor_presets.json`.)

| decision | meaning | the platform sends |
|---|---|---|
| APPROVE | the full order fits the budget | the order as asked |
| REDUCE | only part fits | `allowed_btc` (whole 0.001 BTC contracts) |
| BLOCK | nothing fits | nothing new |
| HOLD | quotes too old to price the risk | nothing new until quotes refresh |

## Retries, duplicates and stale signals (optional fields)
| Field | What it does |
|---|---|
| `signal_id` (string, 1–128 chars) | The same id with the same body returns the stored answer, marked `"replayed": true`, without recomputing. The same id with a different body (for example a bigger size) returns **HTTP 409** with `decision: BLOCK`, so a retry can never be decided twice or swapped for another order. |
| `signal_ts` (unix seconds) | A signal older than `max_signal_age_s` (default 30, from 1 to 300), or more than 60 s in the future, gets `decision: BLOCK`, `allowed_btc: 0` and the flag `stale_signal`; the budget rule is not run. |

The id store lives in one server process. Ids are kept 24 h and never evicted early: at 10,000 ids new ones are refused
(HTTP 400, BLOCK) until old ones expire, so flooding cannot make an id be decided twice. Send `signal_ts` as well, so an
id replayed after 24 h is refused as stale. Answers that allow nothing (BLOCK, HOLD, stale) are not stored, since
deciding them again sends nothing. This demo endpoint has no caller authentication, so one caller could fill the shared
store; a production deployment would authenticate callers and give each its own store and quota. On the hosted copy each serverless instance has
its own store; a production deployment would keep it in a shared store. Tests: `tests/test_precheck.py`.

## Failure semantics: fail closed for new risk

- A malformed request answers **HTTP 400 with `decision: BLOCK`, `allowed_btc: 0`**, never an implicit approve.
- The caller must treat a timeout or any non-200 the same way: send nothing new.
- Reduce-only orders (closing or shrinking positions) do not go through this call, so Sentinel can never stop a
  trader from getting out.

## What v1 checks, and what it does not

v1 runs the budget rule only: it reprices every held leg and the new order with Black-Scholes at each leg's own
implied vol under the stress scenarios, and finds the largest size that keeps the whole account within budget. The
market-health lock and the AI trade-quality check are separate, slower layers (seconds, not milliseconds) and are not
part of v1.

## Measured speed

`research/audit2/precheck_load.py` writes `research/audit2/out/precheck_load.json`. On 17 Dec 2026, one Python process
on the team laptop (Apple Silicon, other jobs running), localhost round trips on the 27 Oct book:

| | p50 | p95 | p99 | throughput |
|---|---|---|---|---|
| one client, 300 calls | 13.1 ms | 18.7 ms | 26.5 ms | 80 checks/s |
| four clients at once, 400 calls | 50.1 ms | 89.4 ms | 105.8 ms | 78 checks/s |

One process is the floor, not a production design: checks are independent, so throughput scales with workers.
Before 17 Dec the same check took about 120 ms; the normal CDF was the bottleneck (SciPy's per-call overhead) and is
now computed with `math.erfc`, giving the same values to within about 2e-16.
