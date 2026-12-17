# Delta Sentinel (Team Claudus)

Team Claudus (Masters' Union) · Techfest IIT Bombay 2026 × Delta Exchange, Algo Trading Innovation Challenge.

**Live demo:** https://sentinel-flax-psi.vercel.app (paper mode) · **Code:** https://github.com/arykv/delta-sentinel · **2-page README (PDF):** [submission/DeltaSentinel_README_TeamClaudus.pdf](submission/DeltaSentinel_README_TeamClaudus.pdf)

Delta Sentinel is one risk supervisor across all of a trader's bots on Delta's Algo Marketplace. Before any bot's
order goes in, it reprices the whole account (every option leg at its own implied vol) under a stress test (BTC ±5%
with IV +10 pts) against the trader's own loss budget. It answers APPROVE, REDUCE (the largest size that fits, in
whole 0.001 BTC contracts), HEDGE (keep the size and buy protective wings), BLOCK, or HOLD (quotes too old), and
later proposes reduce-only fixes.

## Why it matters
**For traders.** Many run several bots. In the controls we could see, nothing checks the bots against each other.
Two option sellers can be exposed to the same BTC move, so together they break a loss limit that neither breaks
alone. Delta's help page says "Subscriptions are isolated", and its risk controls work per subscription
([source](https://www.delta.exchange/support/solutions/articles/80001185498-how-algo-marketplace-works-on-delta-exchange),
checked 17 Dec). Margin asks whether there is enough collateral; Sentinel asks whether the book fits the trader's
budget.

**For Delta.** A hard account limit drops an order that breaks the budget; Sentinel keeps the largest part that
fits. On the live book Sentinel kept about half the order that a hard limit drops. The trade-off: in one replayed
account, Sentinel v3 sent 85% less option volume and $605 less in fees than the unmanaged bots. HEDGE narrows this: on
the admission study's 38 orders, taking HEDGE wherever it was offered gives +9.31% option notional against unmanaged
(REDUCE alone: −29.86%), worst loss within budget every time, but Delta's entry fees still come out 7.31% lower,
because the wings are cheap (post-hoc what-if, entry legs only, wings at model prices:
[research/audit2/out/hedge_volume.md](research/audit2/out/hedge_volume.md)). We have not measured
retention, so we propose a 90-day opt-in pilot: shadow mode first, then recommendations to a random half, measuring
retention, margin calls and net fees per trader against the control group.

## What you see in the demo
The site opens in a **Simple view**; **Show details** opens the full controls. The 2-minute path:

1. Open https://sentinel-flax-psi.vercel.app/?book=admit_27oct, a real hour from our replay (27 Oct): the straddle
   bot asks to sell 1 BTC while the strangle bot is open.
2. Sentinel prices the order alone and on top of the other bot's positions: book alone + order alone →
   together → decision.
3. The answer: **REDUCE** to 0.931 BTC (first choice), or **HEDGE** (second choice): keep 1 BTC and buy protective
   wings for about $144, worst loss $2,242 against the $3,000 budget. **Use REDUCE** and **Use HEDGE** each apply
   their choice to the paper book; the Auto setting explains which one Sentinel picks and why (below).
4. Move the BTC, implied-vol and time sliders. Over budget, Sentinel proposes reduce-only fixes. **Apply (paper)**
   writes a receipt, and each step shows the Delta `POST /v2/orders` body it would send.

The **Order gate** tab sends testnet orders when run locally with your own key.

## How Sentinel decides
Every order gets one answer, checked in this order:

| Check | Answer |
|---|---|
| Quotes older than the limit | **HOLD**: wait for fresh prices (reduce-only exits stay allowed) |
| Market-health lock is on, or the AI check (the frozen volatility forecast) says skip | **BLOCK** new entries |
| The whole order fits the budget with the rest of the account | **APPROVE** |
| Only part fits | **REDUCE** to the largest whole 0.001 BTC size that fits |
| Nothing fits | **BLOCK** |

**REDUCE or HEDGE.** When the answer is REDUCE or a budget BLOCK, Sentinel also prices a HEDGE: keep the order and
buy protective options further out (wings: for each option sold, the same kind 5%, 3% or 1.5% further out, the widest that fits first, so a
straddle becomes an iron butterfly). Both appear side by side with **Use REDUCE** and **Use HEDGE**. The trader sets
once how Sentinel picks between them:

- **Auto (default).** HEDGE is preferred: it keeps the trade (and its volume on Delta) instead of cutting it. Sentinel
  picks HEDGE whenever all three hold, and falls back to REDUCE otherwise:
  1. *It fits:* with the wings, the whole account's worst loss is within budget.
  2. *It pays for itself:* the premium the extra size brings in (the most it can ever earn) is more than the wings
     cost. Otherwise the insurance costs more than the trade it keeps.
  3. *It is affordable:* the wings cost at most a quarter (25%) of the loss budget. Wings are bought options, so the most they
     can lose is that premium, and they can be sold back before expiry.
- **Always REDUCE:** never buys wings.
- **Always HEDGE if it fits:** takes the wings whenever rule 1 holds.

On the 27 Oct book, Auto picks HEDGE for every budget from $1,900 to $2,950. At $2,500 the extra 0.323 BTC earns up to
about $664 for $144 of wings, and the worst loss is $2,242. At exactly $3,000 it picks REDUCE: the extra 0.069 BTC
earns at most about $142 of premium, less than the $144 the wings cost, so the insurance would cost more than the
trade it keeps. Below $1,900 the wings cost more than a quarter of the budget. HEDGE is never offered while quotes are stale, the health lock is on, or the AI check
says skip. Wing prices are Black-Scholes model prices at the sold legs' implied vol: check the live ask before buying.

## How it works
- **Stress repricing** (`supervisor.py`): Black-Scholes repricing of every leg at its own implied vol.
- **Fixes:** a linear programme finds reduce-only cuts that close the fewest contracts, then the cheapest way. It
  flags positions whose cut would *raise* stress, such as hedges.
- **Market-health lock** (`health.py`): a Bayesian change-point detector plus anomaly scores can lock new entries.
  The lock lifts 24 h after the last hour with health below 40; the trader can re-arm entries sooner.
- **Volatility forecast** (`tqe.py`, optional, frozen 16 Dec): ridge regression on 5 realised-vol features from
  Delta India's hourly BTCUSD candles. It can only shrink an order, never enlarge it.
- **Plain-words explanation** (`explain.py`, optional): Google Gemini only words the numbers already on screen. It
  never makes or changes a decision. An answer that adds any number not in Sentinel's calculation is discarded for
  a fixed template.
- **Ask Sentinel** (`POST /api/ask`): the trader asks about the decision on screen ("why this size?", "what if I
  hedge?", "what if BTC falls 5%?"). Gemini answers from Sentinel's numbers only, with the same invented-number check;
  questions that try to change its instructions are never sent to the model.

## Pre-trade API: `POST /api/v1/precheck`
One call per new bot order, before it reaches Delta's order API. It returns the decision, the size allowed and
the reason.
- **Fail closed:** a malformed request answers HTTP 400 with BLOCK; a timeout means send nothing new. Reduce-only
  exits never go through it.
- **Idempotent `signal_id`:** the same id and body returns the stored answer; the same id with a changed body
  returns **HTTP 409** with BLOCK.
- **Stale `signal_ts`:** an old signal is blocked with `allowed_btc: 0`.
- **API key:** set `SENTINEL_PRECHECK_KEY` and every call needs header `X-Sentinel-Key`; a wrong or missing key gets HTTP 401
  and BLOCK. The hosted demo has it on with the public demo key `sentinel-demo-2026` (How it works has both buttons).
- Measured on 17 Dec (one Python process on the team laptop, localhost, other jobs running): p50 13.1 ms, p95
  18.7 ms before the health layer and the hedge search; p50 14.0 ms, p95 40.8 ms after (`research/audit2/precheck_load.py`,
  [docs/PRECHECK_API.md](docs/PRECHECK_API.md)).

Contract and limits: [docs/PRECHECK_API.md](docs/PRECHECK_API.md).

## Evidence
All historical replays, not live results. Full figures and caveats: [FINAL_EVIDENCE.md](FINAL_EVIDENCE.md).
- **Order flow** ([`research/audit2/out/admission_flow.md`](research/audit2/out/admission_flow.md)): +22% BTC and
  +16% fees ($70) vs a hard limit, 0 orders over budget; but most hours over budget (1,042 of 2,017) with entry
  checks alone. Post-hoc follow-up with hourly reduce-only fixes: 405 hours over budget (hard limit 496), drawdown
  −24.7% (hard limit −32.5%), +27% BTC vs the hard limit; 396 fixes cost the trader $289.
- **Account replay** ([FINAL_EVIDENCE.md](FINAL_EVIDENCE.md), §3): one $40,000 account, two option bots, 17 Sep – 10
  Dec 2026. Original bots, no control: **−47.07%**; Sentinel v3 (rules + model): **−4.46%**. v3's −4.46% leans on the
  health lock: new risk was locked in 59% of hours. v3 protected the account by trading less, not by picking
  trades: exposure-matched fixed sizes did about as well ([`STUDY_V3.md`](STUDY_V3.md)).
- **Health lock** ([`research/audit2/out/health_event_study.md`](research/audit2/out/health_event_study.md)):
  Calibrated (1.2% of hours), next 24 h 1.18x as volatile (CI 1.01–1.33), but no better than a big-candle rule and
  no early warning.
- **Real testnet order** ([`research/testnet/venue_order_test_17dec.md`](research/testnet/venue_order_test_17dec.md)):
  a 2-contract BTCUSD perpetual limit buy (Delta order id 2182418438) was placed, resized to 1 and cancelled on Delta's testnet.
  Option order: Sentinel sized a short BTC strangle (19 Dec 46,800 call / 44,200 put) from 50 to 48 contracts a leg to fit a $50 stress budget, then sent both legs as post-only sell limits (17 Dec, with Aryan's approval): call 2182448417 filled 48 @ 405, put 2182448418 cancelled unfilled after 60 s (`research/testnet/option_order_17dec.md`).
- **Retracted:** our earlier +9.1% summed 12 one-week runs, which cut off two losing trades.

## Limits
- **Paper on the hosted copy:** Delta accepts trading keys only from whitelisted IPs, and Vercel's IPs change. The
  perpetual hedge is tested only against a signature-checking mock.
- **BTC only.**
- **The AI does not pick profitable trades.** The forecast's smaller errors (QLIKE 0.396 vs EWMA 0.682) come from a
  slice also used to choose the model, and the 95% interval includes zero.
- **Retention is not measured;** the cohort and break-even figures in the app use hypothetical inputs.
- The supervisor has no historical performance validation; v3's rules were designed after the 12 weeks were known.

## Run it locally
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # Python 3.9 or newer
.venv/bin/python server.py                      # http://localhost:8800
.venv/bin/python -m unittest discover -s tests  # 210 tests
```
**Testnet key:** create it on Delta India's Demo account (Read + Trading, your own IP whitelisted). Export
`DELTA_TESTNET_API_KEY` and `DELTA_TESTNET_API_SECRET`, or put those two `NAME=value` lines in
`~/.sentinel/testnet.env` with `chmod 600`. The secret is never shown, logged or returned. Optional Gemini key:
`GEMINI_API_KEY` or `~/.sentinel/google.env`. Production hosts are refused in code.

Commit hashes cited in the docs come from the team's private repository; check the frozen model against the
SHA-256 values in `FORWARD_PREREG.md`.
