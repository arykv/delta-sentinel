# Delta Sentinel

**by Team Claudus** · Masters' Union · Techfest IIT Bombay 2026 × Delta Exchange, Algo Trading Innovation Challenge

One pre-trade risk check across all of a trader's bots on Delta's Algo Marketplace.

**The problem.** Many traders run several bots at once. Delta's help page says "Subscriptions are isolated", and risk
controls work per subscription ([source](https://www.delta.exchange/support/solutions/articles/80001185498-how-algo-marketplace-works-on-delta-exchange), checked 17 Dec).
Two option-selling bots can be exposed to the same BTC move. Each one passes its own check. Together they break the
loss limit the trader set. Margin asks whether there is enough collateral. Sentinel asks whether the whole account
fits the trader's own loss budget, before the next bot order reaches Delta.

**Live demo:** https://sentinel-flax-psi.vercel.app (paper mode, no login) · **Code:** https://github.com/arykv/delta-sentinel ·
**2-page README:** [submission/DeltaSentinel_README_TeamClaudus.pdf](submission/DeltaSentinel_README_TeamClaudus.pdf)

A per-order check sees one order. Sentinel reprices the whole account, every bot's open legs plus the new order, under
the same BTC shock, and answers before the order is sent: APPROVE, REDUCE to the largest size that fits, or BLOCK, with
HEDGE offered when buying protection keeps more of the trade.

![Delta Sentinel, Portfolio view: the 27 Oct book. Open positions $1,166, new order $2,622, together $3,163, $163 over a $3,000 budget. Sentinel answers REDUCE to 0.931 BTC.](docs/img/portfolio.png)

## What to click in 2 minutes

1. Open https://sentinel-flax-psi.vercel.app/?book=admit_27oct. It is a real hour from our replay (27 Oct 2026,
   12:00 UTC): the straddle bot asks to sell 1 BTC while the strangle bot is already open. Budget: $3,000.
2. Press **2-minute tour** at the top of the page. It walks through the screen one step at a time.
3. Read the account check. Open positions alone: $1,166 of stress loss. New order alone: $2,622. Both together:
   $3,163, which is $163 over budget.
4. Read the answer: **REDUCE** to 0.931 BTC, or **HEDGE**: keep 1 BTC and buy protective wings for about $144,
   worst loss $2,242.
5. Drag the budget slider. The server recomputes every number. **Use REDUCE** or **Use HEDGE** updates the paper
   book; nothing is sent to Delta from the hosted copy.
6. Open **How it works** and press **Send the 27 Oct order to the API** for a real HTTP call to the pre-trade check.

**Show details** adds the market sliders, model card, order previews and stress grid; **Full** shows every panel.

## Results at a glance

The account, order-flow and HEDGE results are historical replays, not live trading.

| Metric | Value | What it means | Source |
|---|---|---|---|
| Account replay | **−4.46%** vs **−47.07%** | One $40,000 account, two option-selling bots, 17 Sep – 10 Dec 2026, same end time. Sentinel v3 (rules + model) vs the same bots with no control. It protected the account by trading less, not by picking trades. | [FINAL_EVIDENCE.md](FINAL_EVIDENCE.md) §3 |
| Order flow vs a hard account limit | **+22%** BTC admitted, 0 orders over budget | 26.928 vs 22.000 BTC over 2,017 replayed hours. Delta fees +16% ($512 vs $442). The catch: entry checks alone left 1,042 hours over budget (hard limit: 496). | [admission_flow.md](research/audit2/out/admission_flow.md) |
| Real Delta testnet order | **50 → 48** contracts a leg | Sentinel cut a short BTC strangle to fit a $50 stress budget ($51.12 at full size, $49.07 at 48). Call 2182448417 filled 48 @ 405. Put 2182448418 cancelled unfilled after 60 s. Demo account, no real money. | [option_order_17dec.md](research/testnet/option_order_17dec.md), [testnet_proof.json](web/testnet_proof.json) |
| Algo Marketplace today | **2,427** subscriptions, 15 strategies | Delta's public `GET /v2/strategies`, read 17 Dec 2026 11:23 UTC. Each strategy is risk-checked on its own. Summed per strategy, so a trader in two strategies counts twice. | [marketplace_xray_snapshot.json](data/marketplace_xray_snapshot.json) |
| HEDGE instead of cutting | **+9.31%** option notional vs unmanaged | Post-hoc what-if on the order-flow study's 38 orders. Worst loss at most $2,999.72 against $3,000. Delta entry fees still 7.31% lower than unmanaged. Entry legs only, wings at model prices. | [hedge_volume.md](research/audit2/out/hedge_volume.md) |
| Pre-trade API speed | p50 **14.0 ms**, p95 **40.8 ms** | One Python process on the team laptop, localhost, other jobs running, 17 Dec. Not a dedicated server. | [docs/PRECHECK_API.md](docs/PRECHECK_API.md) |
| Tests | **210** pass | No network, no keys. CI runs them on Python 3.10, 3.12 and 3.13. | [tests/](tests), [.github/workflows/tests.yml](.github/workflows/tests.yml) |

## Proof you can check

| Claim | Evidence | Record |
|---|---|---|
| Sentinel sized a real Delta order | 17 Dec, Delta India testnet: a short BTC strangle (19 Dec 46,800 call / 44,200 put) cut from 50 to 48 contracts a leg to fit a $50 stress budget. Call 2182448417 filled 48 @ 405; put 2182448418 cancelled unfilled after 60 s. | [option_order_17dec.md](research/testnet/option_order_17dec.md), [testnet_proof.json](web/testnet_proof.json) |
| It can place, resize and cancel on Delta's order API | 17 Dec: order 2182418438 (2-contract BTCUSD perpetual limit buy) placed, resized to 1, cancelled; position and wallet unchanged. | [venue_order_test_17dec.md](research/testnet/venue_order_test_17dec.md) |
| Over-budget orders send nothing | Blocked orders produce no order call; malformed, stale, unauthenticated or altered re-sent requests answer BLOCK. | [docs/PRECHECK_API.md](docs/PRECHECK_API.md), [tests/](tests) |
| The studies reproduce | The order-flow, HEDGE and health-lock scripts regenerate their committed result files exactly; the presets rebuild matches logged stress ($1,166.3 logged vs $1,166.31 recomputed). | [Evidence and how to reproduce](#evidence-and-how-to-reproduce) |

**Where the numbers come from.** All market data is Delta's own; nothing is synthetic except where marked.

| Data | Delta source | Used for |
|---|---|---|
| Live option and BTC quotes | Delta India public `GET /v2/tickers`, no key | Portfolio view, paper orders, live re-check |
| Hourly BTC candles and option mark candles | public `GET /v2/history/candles` (`MARK:` symbols) | Account replay, order-flow study, health lock |
| Algo Marketplace strategies | public `GET /v2/strategies` | 2,427 subscriptions, per-strategy stress |
| Option fee fields | product API, read 15 Dec | Delta fee figures in the studies |
| Positions, wallet, orders | signed `GET /v2/positions/margined`, `GET /v2/wallet/balances`, `POST`/`PUT`/`DELETE /v2/orders`, **testnet only** | The real book before sizing, the testnet orders above |

## How it works

Sentinel sits between a bot's order and Delta's order API. Each order gets one answer and a reason first.

| Step | What happens | Code |
|---|---|---|
| 1. A bot wants to trade | The bot sends its order as it does today. Quotes come from Delta India's public API, no key needed. | Delta `GET /v2/tickers` |
| 2. Account check | Reprice every open leg of every bot, plus the new order, with Black-Scholes at each leg's own implied vol, under BTC ±5% with implied vol +10 pts. Keep the largest size, in whole 0.001 BTC contracts, that fits the budget. | `supervisor.py` |
| 3. Market and model checks | The market-health lock stops new risk after a top-1% hour. In the Portfolio view, a frozen volatility forecast with 10,000 simulated paths blocks an order with no positive expected P&L. Both can only shrink or block an order, never enlarge it. | `health.py`, `tqe.py` |
| 4. The trader sees why | The decision, the reason and the Delta order body are shown before anything is sent. The plain-words text never changes a decision. | `explain.py` |
| 5. Delta API | Only after the trader's click: signed `POST`, `PUT` and `DELETE /v2/orders`, to Delta India testnet only. Production hosts are refused in code. | `delta_testnet.py` |

**The answers.** Checked in this order; the smallest size any layer allows wins.

| Answer | When | What the platform sends |
|---|---|---|
| **HOLD** | Quotes are too old to price the risk | Nothing new until quotes refresh (exits still pass) |
| **BLOCK** | The health lock is on and the order adds risk, the model check says skip, nothing fits, or the request is bad or stale | Nothing new |
| **APPROVE** | The whole order fits the budget with the rest of the account | The order as asked |
| **REDUCE** | Only part fits | `allowed_btc`, in whole 0.001 BTC contracts |
| HEDGE (an alternative, not a fifth verdict) | Offered next to REDUCE or a budget BLOCK: keep the size and buy wings (for each option sold, the same kind 5%, 3% or 1.5% further out, widest that fits first), or a BTCUSD perpetual when the loss is one-sided | The trader or bot chooses. Never offered while quotes are stale, the lock is on, or the model check says skip |

**REDUCE or HEDGE.** The trader picks once: **Auto** (default), **Always REDUCE**, or **Always HEDGE if it fits**.
Auto takes HEDGE only if all three hold: (1) with the wings, the whole account fits the budget; (2) the premium the
extra size brings in, the most it can ever earn, is more than the wings cost; (3) the wings cost at most 25% of the
budget. On the 27 Oct book Auto picks HEDGE for budgets from $1,900 to $2,950. At $3,000 it picks REDUCE: the extra
0.069 BTC earns at most about $142, and the wings cost about $144. Wing prices are model prices: check the live ask.

**Why it also re-checks the held book.** In the account replay, v3 checked risk only at entry, then sat above its
$3,000 budget for 119 hours (peak $5,664, 30 Oct 10:00 UTC). On that hour's book the supervisor proposes closing
0.688 BTC for about $24, bringing stress to $2,993 ([FINAL_EVIDENCE.md](FINAL_EVIDENCE.md) §7). A linear programme
picks the reduce-only cut that closes the fewest contracts, then the cheapest, and flags hedges whose close raises stress.

**Ask Sentinel** (`POST /api/ask`). The trader asks about the decision on screen ("why this size?", "what if BTC falls
5%?"). Answers are built only from Sentinel's own numbers: a fixed template, or Google Gemini when a key is set. A
Gemini answer that adds any number Sentinel did not compute is discarded for the template. Questions that try to
change its instructions are never sent to the model.

### Pre-trade API: `POST /api/v1/precheck`

```
bot order ──> POST /api/v1/precheck ──> APPROVE / REDUCE ──> Delta POST /v2/orders (allowed size only)
                    │               └──> BLOCK / HOLD ─────> nothing new is sent
                    └── timeout, error or HTTP 400 ────────> treated as BLOCK (fail closed)
reduce-only exits never go through the check
```

Try it against the hosted demo (needs `jq`). This sends the same request as the site's button:

```bash
S=https://sentinel-flax-psi.vercel.app        # or http://localhost:8800
curl -s $S/api/sup/presets \
  | jq '.presets[] | select(.id=="admit_27oct") | {positions, S0, t0, budget: 3000, order}' \
  | curl -s -X POST $S/api/v1/precheck \
      -H 'Content-Type: application/json' -H 'X-Sentinel-Key: sentinel-demo-2026' -d @-
```

The hosted demo requires the header `X-Sentinel-Key: sentinel-demo-2026` (a public demo key, shown on purpose; a real
deployment gives each platform its own). Without it the answer is HTTP 401 and BLOCK. The budget rule answers
REDUCE, `allowed_btc` 0.931, with the HEDGE alternative in `hedge`. The health lock reads the current hour: while it is
on, the answer is BLOCK with `allowed_if_unlocked: 0.931`. Contract: [docs/PRECHECK_API.md](docs/PRECHECK_API.md).

## Why Delta could ship it

**Integration point.** One call per new bot order, between the bot and `POST /v2/orders`. Delta would host the hook,
the trader's budget setting and the order API. It already holds the positions and quotes the call needs. The check
holds no exchange keys: it decides from what the request sends.

**Latency, measured on 17 Dec** on the team laptop (Apple Silicon), one Python process, localhost, 27 Oct book,
other jobs running ([docs/PRECHECK_API.md](docs/PRECHECK_API.md), [precheck_load.json](research/audit2/out/precheck_load.json),
[precheck_scaling.json](research/audit2/out/precheck_scaling.json)):

| Path | p50 | p95 | Throughput |
|---|---|---|---|
| Pre-trade API, one client, 300 calls (budget rule + cached health lock) | 14.0 ms | 40.8 ms | 59 checks/s |
| Same, four clients at once, 400 calls | 52.5 ms | 121.0 ms | 66.6 checks/s |
| Earlier run, before the health layer and the hedge search | 13.1 ms | 18.7 ms | 80 checks/s |
| Four copies of the server over HTTP (earlier code, budget rule only) | 56.55–59.08 ms | 200.89–201.08 ms | 200.4–204.5 checks/s, 0 errors |

The first call of each hourly bar computes the health reading (1.5 to 3.3 s in four runs). The model check takes
seconds, so it stays in the Portfolio view. More processes add throughput, less than linearly on this busy laptop.

**Fail-closed behaviour.**
- A malformed request answers HTTP 400 with BLOCK and `allowed_btc: 0`. A timeout or any non-200 means: send nothing new.
- The same `signal_id` with the same body returns the stored answer. With a changed body it returns HTTP 409 and BLOCK.
- A stale `signal_ts` (default over 30 s old) is blocked with `allowed_btc: 0`. A missing or wrong key gets HTTP 401 and BLOCK.
- Reduce-only exits skip the call, so an outage cannot keep a trader in a position.
- One stated exception: if the health lookup fails, that layer reads "unavailable" and does not block, so a
  candle-feed outage does not halt all trading. The budget rule still fails closed.

**Safety in the order code.** Production hosts are refused. Signed writes are never retried. A write with no reply
stops as "outcome unknown" until the order is looked up by its client order ID. At most 50 contracts per call. The
key file is readable only by its owner and never logged.

**The trade-off for Delta.** In the account replay, v3 paid Delta $604.78 less in fees than the unmanaged bots (−86%)
and traded 85% less option notional; the trader ended $17,042.78 ahead. HEDGE narrows the volume gap. Retention is not
measured, so we propose a 90-day opt-in pilot: shadow mode first, then recommendations to a random half of multi-bot
users, measuring retention, margin calls and net fees per trader against a control group, with a kill rule if net fees
per trader fall.

## What we tested before looking at the answer

| Pre-registered test | Result | Verdict |
|---|---|---|
| Health lock, 7,816 out-of-sample hours | Locked 1.2% of hours (designed for 1%); the next 24 h were 1.18x as volatile (95% CI 1.01–1.33). A plain big-candle rule did as well. | Calibrated, no early warning |
| Did the stress number bound real 24 h losses? 475 held hours, Delta's recorded marks | Held in 94.53% of hours (95% CI 86.02–100%); 98.95% over 4 h. All 26 breaches are one episode, the 2–3 Dec crash (BTC −14.33% at the worst hour), losses up to 4.888x the estimate. | Usually; failed in the crash |
| Can a learned shock replace the fixed ±5%? 2,919 held-out hours | Better coverage (95.72% vs 91.09%), but an average shock of 6.60% broke the 5.00% width bar set in advance. | Failed; not used |
| Order flow: per-bot vs hard limit vs Sentinel | +22% BTC admitted vs the hard limit, 0 orders over budget. | Passed |
| Forward test of frozen v3, 16–31 Dec | Running; no decisions yet on 17 Dec. | Pending |

Sources: [health_event_study.md](research/audit2/out/health_event_study.md), [FINAL_EVIDENCE.md](FINAL_EVIDENCE.md) §5, [adaptive_stress.md](research/audit2/adaptive_stress.md), [admission_flow.md](research/audit2/out/admission_flow.md), [FORWARD_PREREG.md](FORWARD_PREREG.md).

## Evidence and how to reproduce

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # numpy, scipy, requests
.venv/bin/python server.py                                  # http://localhost:8800
.venv/bin/python -m unittest discover -s tests              # 210 tests, no network, no keys
.venv/bin/python research/audit2/build_evidence.py          # rebuilds data/corrected_evidence.json
.venv/bin/python build_supervisor_presets.py                # 3 historical books: logged vs recomputed stress
.venv/bin/python research/audit2/admission_flow.py          # order-flow study
.venv/bin/python research/audit2/hedge_volume.py            # HEDGE what-if
.venv/bin/python research/audit2/health_event_study.py      # health-lock event study
```

| Result | Where it is written |
|---|---|
| Account replay at the same end time, fees, notional; v3 vs exposure-matched fixed sizes and placebos | [FINAL_EVIDENCE.md](FINAL_EVIDENCE.md) §3–4, [CORRECTED_EVIDENCE.md](CORRECTED_EVIDENCE.md) §1–3, `data/corrected_evidence.json` |
| Order flow: per-bot vs hard limit vs Sentinel (pre-registered), plus post-hoc hourly fixes | [research/audit2/out/admission_flow.md](research/audit2/out/admission_flow.md) |
| HEDGE volume what-if (post hoc) | [research/audit2/out/hedge_volume.md](research/audit2/out/hedge_volume.md) |
| Health lock event study (pre-registered, 7,816 out-of-sample hours) | [research/audit2/out/health_event_study.md](research/audit2/out/health_event_study.md) |
| Did the stress number bound real losses? | [FINAL_EVIDENCE.md](FINAL_EVIDENCE.md) §5, `research/audit2/out/stress_coverage.json` |
| Testnet orders and Delta's raw replies | [research/testnet/](research/testnet), [web/testnet_proof.json](web/testnet_proof.json) |
| Forecast metrics, what is out of sample, the pre-registered forward test (16–31 Dec) | [FINAL_EVIDENCE.md](FINAL_EVIDENCE.md) §5–6, [STUDY_V3.md](STUDY_V3.md), [FORWARD_PREREG.md](FORWARD_PREREG.md) |

Replay setup: Delta's hourly option marks, fills one hour after the signal, 1.5% cost per fill. Delta fees use the
option fee fields Delta India's product API returned on 15 Dec (taker 0.01% of notional, capped at 3.5% of premium).

**Testnet key (optional).** Create it on Delta India's Demo account (Read + Trading, your own IP whitelisted). Export
`DELTA_TESTNET_API_KEY` and `DELTA_TESTNET_API_SECRET`, or put those two `NAME=value` lines in `~/.sentinel/testnet.env`
with `chmod 600`. The secret is never shown, logged or returned. The **Order gate** tab then sends testnet orders.
Optional Gemini key: `GEMINI_API_KEY` or `~/.sentinel/google.env`. A local server needs `SENTINEL_PRECHECK_KEY` only
if you want the API key check on.

## Honest limits

- **Paper on the hosted copy.** Delta accepts trading keys only from whitelisted IPs, and Vercel's IPs change. Testnet
  orders run from the team laptop. The option order above was sized by `supervisor.py` and sent by
  `research/testnet/option_order.py`; in the web app, option orders are previews of the Delta order body. The
  perpetual hedge is tested only against a signature-checking mock.
- **All performance evidence is historical replay.** v3's rules were designed after the 12 weeks were known, so the
  result is retrospective, not blind. One account, two similar bots, one asset, 12 weeks.
- **v3 protected the account by trading less.** Fixed sizes matched to v3's exposure ended $216–$564 above it, none
  significant. Random skipping at v3's rate matched or beat it in 17% of 200 trials. v3's −4.46% leans on the health
  lock, which locked new risk in 59% of hours.
- **The forecast does not pick profitable trades.** Its lower error (QLIKE 0.396 vs EWMA 0.682) comes from a slice
  also used to choose the model, and the 95% interval includes zero. It beat implied vol on 45.3% of decisions.
- **The health lock** is calibrated (1.2% of hours) and the next 24 h were 1.18x as volatile (CI 1.01–1.33), but a
  plain big-candle rule did as well, and it gives no early warning.
- **The stress number is a tested set, not a bound.** It covered the next 24 h loss in 94.53% of the hours v3 held
  options. All 26 breaches were one episode, the 2–3 Dec crash, with losses up to 4.888 times the estimate.
- **Entry checks alone leave risk on the book:** 1,042 of 2,017 hours over budget in the order-flow study. Hourly
  reduce-only fixes cut that to 405, but that follow-up was designed after seeing the result.
- **Retention is not measured.** The app's cohort and break-even figures use hypothetical inputs; the pilot would measure it.
- **The supervisor has no historical performance validation.** It is new and paper-only. The pre-registered forward test of
  frozen v3 (16–31 Dec) is running and had no decisions yet on 17 Dec.
- **BTC only.** Shocks move all implied vols in parallel; skew is not modelled. **Not built:** a real Algo Marketplace
  hook (the bots here are simulated), hedges on testnet, a shared signal-id store, more than one server process.
- **Retracted:** our earlier +9.1% summed 12 one-week runs, which cut off two losing trades.

## Repo map

| Path | What it is |
|---|---|
| `supervisor.py` | Stress repricing, sizing, HEDGE search, reduce-only fixes |
| `precheck.py`, `docs/PRECHECK_API.md` | The pre-trade API and its contract |
| `server.py`, `api/index.py`, `web/index.html` | Demo server (stdlib HTTP), hosted entry point, the single-page app |
| `health.py`, `tqe.py`, `explain.py` | Market-health lock; frozen volatility forecast (v3); plain words and Ask Sentinel |
| `gate.py`, `execution.py`, `delta_testnet.py` | Order gate (duplicate, tampered, stale and reversing alerts), execution layer, testnet client |
| `marketplace.py`, `xray.py` | Delta's public strategy list and per-strategy stress |
| `research/audit2/`, `research/audit/`, `research/testnet/` | Study scripts and outputs; testnet order scripts and records |
| `FINAL_EVIDENCE.md`, `CORRECTED_EVIDENCE.md`, `RESULTS.md`, `STUDY_V3.md`, `FORWARD_PREREG.md` | Evidence, corrections, study history, pre-registration |
| `data/` | Frozen Delta data, replays, presets and study outputs |
| `tests/`, `submission/` | 210 unit tests; the 2-page README (PDF and HTML) |

Commit hashes cited in the docs come from the team's private repository. Check the frozen model against the SHA-256
values in `FORWARD_PREREG.md`.

**Team Claudus, Masters' Union** · Aryan Rao and Priyam Rupapara · Team UID TM-7D302AB97D3
