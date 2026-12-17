# Delta Sentinel: one risk supervisor for all of a trader's bots

Team Claudus (Masters' Union) · Techfest IIT Bombay 2026 × Delta Exchange, Algo Trading Innovation Challenge.

**Live demo:** https://sentinel-flax-psi.vercel.app (paper mode) · **Local:** `.venv/bin/python server.py` →
http://localhost:8800 (paper mode, plus Delta testnet orders with your own key, sent only after a click).

## The problem
A trader on the Algo Marketplace often runs several bots. Each one may size itself sensibly, but in the controls we could see, nothing checks the
bots against each other. Two option sellers can be exposed to the same BTC move, so together they break a loss limit that neither
breaks alone. Stops act one position at a time. Margin, portfolio margin included, asks whether there is enough
collateral for the exchange; Sentinel asks whether the book fits the loss budget the trader chose, and answers with a
smaller size or reduce-only fixes.
Delta's own Algo Marketplace help page describes the design: "Subscriptions are isolated, so you can copy multiple
strategies independently at once", and it recommends subscribing to several. The risk controls it lists (a trailing
stop loss, force exit, immediate exit) all work per subscription
([source](https://www.delta.exchange/support/solutions/articles/80001185498-how-algo-marketplace-works-on-delta-exchange),
checked 17 Dec).

## The journey (Portfolio tab, the first screen)
1. **Pick a book** (live Delta India quotes, or one of three real hours from our replay) and **set a risk budget**:
   the most you accept losing in the stress test (default: BTC ±5% with implied vol +10 points).
2. **A bot asks to trade.** Sentinel prices the order alone and on top of every other bot's positions, then answers
   **APPROVE, REDUCE or BLOCK** in plain words. REDUCE gives the largest size that fits, in whole 0.001 BTC contracts.
   *Example, live quotes at 07:55 IST on 17 Dec, $1,500 budget:* the book alone loses $875 and the order alone
   $1,082, so each fits; together they lose $1,957, so the order is cut to about 0.58 BTC. A strip at the top of
   the screen shows exactly this: book alone + order alone → together → decision.
3. **AI check, in the same decision:** the frozen volatility model asks whether the option premium pays for the
   volatility it forecasts. If not, it turns the rules' answer into BLOCK. Move the implied-vol slider down and the
   model flips to SKIP live; a switch shows the rules-only answer beside it.
4. **Alternatives:** a smaller size, skipping, or making room by trimming other positions, each with stress after,
   budget left and estimated cost.
5. **Move the market.** Sliders for BTC, implied vol and time reprice every position. Over budget, Sentinel proposes
   **reduce-only** fixes: an optimiser that closes the fewest contracts, then the cheapest way, plus simple cuts for
   comparison. It flags positions whose cut would *raise* stress, such as hedges. **Apply (paper)** writes a receipt.
   Each decision and the recommended fix show the Delta `POST /v2/orders` bodies they would send (reduce-only for
   fixes), built by the same validator the testnet client sends with; bodies above this demo's 50-contract cap are
   marked preview-only.

A strip under the header shows the real connection state (testnet login, last sync, quote age, environment). On the live
book, quotes over 30 minutes old make the server hold new orders (HOLD) until fresh quotes are loaded. The
**Order gate** tab sends testnet orders: place, resize, hedge, cancel. Other tabs hold the replay and the evidence.

## The AI (the decisions all run in this repo)
- **Volatility forecast** (`tqe.py`, frozen 16 Dec): ridge regression on 5 realised-vol features from Delta India's hourly
  BTCUSD candles (in use it reads the MARK:BTCUSD price). It drives 10,000 block-bootstrap paths; enter only if
  expected P&L after costs and stops is above 0.
- **Market health** (`health.py`): a Bayesian change-point detector plus anomaly scores, which can lock new entries.
  Tested out of sample (pre-registered, 7,816 hours): it fires on 1.2% of hours (designed for 1%), and the next 24 h after a
  lock are 1.18x as volatile as normal (95% CI 1.01 to 1.33), but a plain big-candle rule does as well and it gives
  no early warning. It is a calibrated circuit breaker, not a forecast
  (`research/audit2/out/health_event_study.md`).
- **Supervisor** (`supervisor.py`): Black-Scholes repricing of every leg at its own implied vol, and a linear
  programme for the reduce-only fixes.
- **"Explain in plain words"** (`explain.py`, optional): Google Gemini turns the numbers already on screen into a short
  explanation. It never makes or changes a decision. An answer containing any number not in Sentinel's calculation
  is discarded for a fixed template, which is also shown when no key is set (key: `GEMINI_API_KEY` or
  `~/.sentinel/google.env`, `chmod 600`).

## What is real, simulated or hypothetical
| Part | Status |
|---|---|
| Market data | **Live** from Delta India's public API: option quotes recorded every 5 min while the team laptop is awake (with gaps); read directly when the recording is over 15 min old (always, on the hosted copy). |
| Delta testnet | **Login verified 17 Dec:** signed read-only requests (position, orders, demo wallet) to `cdn-ind.testnet.deltaex.org` succeeded from the team laptop. **Real testnet order 17 Dec from the venue:** a 2-contract BTCUSD perpetual limit buy was placed, resized to 1 and cancelled on Delta (`research/testnet/`); no option order has been sent to testnet (option order bodies are preview only); hedge is tested against a signature-checking mock. Production hosts are refused in code. |
| Hosted copy | Paper only: our testnet key is used only from whitelisted IPs (Delta's Demo key page says only IP addresses located in India can be whitelisted), and Vercel's IPs change. |
| Portfolio supervisor | **New on 17 Dec, paper only.** Unit-tested; historical books reproduce the audit's logged stress to its logged precision (30 Oct: $5,663.65 vs $5,663.6 logged); **no historical performance validation**. |
| 12-week results | Historical simulation on Delta's recorded hourly option marks, 1.5% cost per fill. |
| Retention and business figures | Hypothetical inputs in the calculator. |

## Evidence (one $40,000 account, two option bots, 17 Sep – 10 Dec 2026, same end time for every policy)
| Policy | Return | Worst drawdown | Delta fees |
|---|---|---|---|
| Original bots, no control | **−47.07%** | −62.7% | $702 |
| Sentinel v2 (rules) | −24.02% | −28.7% | $328 |
| **Sentinel v3 (rules + model)** | **−4.46%** | −11.2% | $97 |
| Fixed sizes matched to v3's exposure (0.175–0.225 BTC) | −3.05% to −3.92% | −5.9% to −7.5% | – |
| Fixed 0.05 BTC + stops (v3's average per *request*, chosen in hindsight) | −0.78% | −1.6% | $34 |

- **v3's −4.46% leans on the health lock:** new risk was locked in 59% of hours, because the replay re-arms the lock only
  at week boundaries. In the v1 study, re-arming after 24 healthy hours cut the gain over stops from +1.9 to +1.0 pp a
  week (`RESULTS.md`); v3 has not been re-run that way.
- **v3 protected the account by trading less, not by picking trades:** exposure-matched fixed sizes did about as
  well. The 9 entries it approved averaged −$11 a trade at settlement and the 42 it skipped −$577, but random picks of
  9 did as well 13% of the time (`STUDY_V3.md`).
- **Our earlier +9.1% is retracted:** it summed 12 one-week runs, which cut off two losing trades.
- **v3 checked risk only at entry** and then spent 119 hours over its budget; the supervisor closes that gap.
- **Forecast:** QLIKE 0.396 vs EWMA 0.682 on a validation slice that was also used to choose the model, with
  overlapping targets; the 95% interval includes zero. Smaller forecast errors at best, not trading gains.

## The case for Delta
The **Case for Delta** tab opens on order flow: the same order under a per-bot check (sent in full, account over
budget), a hard account limit (blocked outright) and Sentinel (the largest size that fits). On the live book Sentinel
kept about half the order that a hard limit drops. Over 12 weeks of recorded marks (pre-registered, every order, one
$40,000 account, two bots, $3,000 budget): sizing down admitted 22% more BTC and 16% more fees than rejecting on
breach, with no order sent over budget; the per-bot check sent 17 orders that took the account over budget. But
Sentinel's entry check alone left the most hours over budget (1,042 of 2,017), because held positions drift. Adding
its hourly reduce-only fixes (a follow-up designed after that result) cut this to 405 hours, fewer than the hard
limit's 496, with the shallowest drawdown (−24.7% vs −32.5%) and still 27% more BTC admitted; the 396 small fixes cost
the trader $289. The extra fees are tens of dollars on one account, so the case is order flow kept
(`research/audit2/out/admission_flow.md`). The replay below is the v2/v3 gates.
In one replayed account (2.76 months of rebuilt Delta history, not a live result), v3 ended with $17,043 more than the
unmanaged bots and no margin call, but sent 85% less option volume and $605 less in fees. The calculator shows protected traders must stay active about 7.2× as long (v3) to pay that back. We have not
measured retention, so we propose a 90-day opt-in pilot: shadow mode first, then recommendations to a random half,
measuring retention, margin calls and net fees per trader against the control group.

**Lifetime fees (cohort model, Case for Delta tab, `cohort.py`).** It takes each rule's measured 12-week account path
and fees, and replays them for 4,000 simulated traders (whole weeks resampled, every rule sees the same weeks). It
assumes a trader quits at a 50% drawdown from peak and also leaves 3% a month for other reasons; both are inputs.
Today's per-bot check: a median 3.1 months of trading and $671 of fees per trader. Sentinel at entry: 6.9 months and
$1,617 (+141%). Sentinel with hourly fixes (post hoc): +123%. It stays ahead for every quit line from 20% to 70%. A
hard account limit: −2%. The catch: these 12 weeks lost money under every rule. In a flat market (same swings, no
trend), entry-only Sentinel is about break-even with today (−13% to +29%, depending on the quit line), and only the
version with fixes stays ahead (+1% to +128%). Retention itself is not measured; the pilot measures it.

## How Delta would call it: `POST /api/v1/precheck`
One call per new bot order, before it reaches Delta's order API. In: the account's positions, the new order, the
trader's budget. Out: APPROVE, REDUCE, BLOCK or HOLD, the size allowed and the reason. Fail closed for new risk: a
malformed request answers HTTP 400 with BLOCK, and a timeout means send nothing new; reduce-only exits never go
through it. Measured on 17 Dec (one Python process on the team laptop, localhost): p50 13.1 ms, p95 18.7 ms, about 80
checks a second; four clients at once p50 50.1 ms, p95 89.4 ms (`research/audit2/precheck_load.py`). Contract and
limits: [docs/PRECHECK_API.md](docs/PRECHECK_API.md). The How it works tab sends a real request to it.

## Run and test
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # Python 3.9 or newer (tests pass on 3.9.6 with numpy 2.0 and on 3.14)
.venv/bin/python server.py                      # http://localhost:8800
.venv/bin/python -m unittest discover -s tests  # 161 tests
```
**Testnet key:** create it yourself on Delta India's Demo account (Read + Trading, your own IP whitelisted). Either
export `DELTA_TESTNET_API_KEY` and `DELTA_TESTNET_API_SECRET` before starting the server, or put those two
`NAME=value` lines in `~/.sentinel/testnet.env` with `chmod 600`. The secret is never shown, logged or returned; the
screen shows only the last 4 characters of the key ID, so you can tell which key is loaded. The hosted copy never reads
that file.

Files: `supervisor.py` (portfolio supervisor) · `gate.py`, `delta_testnet.py` (order gate, signed testnet client) ·
`tqe.py`, `health.py` (model, market health) · `server.py`, `web/index.html` (API, dashboard) · `research/` (audits).
Team-internal prep notes (scorecards, Q&A prep, briefings) are not in the public repository; a few audit files
refer to them by name.

**History:** the public repository is a snapshot of the team's private repository, so commit hashes cited in the docs
(`6c6995b`, the v3 freeze, and others in `STUDY_V3.md`) are not in its history. To check the frozen model files, compare
the SHA-256 of `tqe.py` and `data/tqe_model.json` with the values in `FORWARD_PREREG.md`.
