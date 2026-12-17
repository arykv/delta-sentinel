# Hedge volume what-if (POST HOC: same 17 Sep - 10 Dec 2026 period; HEDGE designed 17 Dec 2026)

1. Flow: the 38 entry requests of research/audit2/admission_flow.py P3 (re-run identical); 19 were REDUCE/BLOCK, 15 had hedge_wings and took HEDGE (11 at the full 1.0 BTC). Entry legs only, decision-hour prices.
2. Option notional: unmanaged $5,933,638.36, REDUCE $4,161,659.35 (-29.86%), HEDGE $6,485,969.73 (+9.31%); contracts 76,000 / 53,856 / 84,188.
3. Delta entry fees: unmanaged $580.80, REDUCE $415.60 (-28.44%), HEDGE $538.33 (-7.31%); wing premium paid $3,886.72.
4. Worst loss after hedge: max $2,999.72 (supervisor) / $2,999.72 (study.scen_pnl re-check) vs the $3,000 budget.
5. Limits: decision-level, path not re-simulated, wings at model price, one window/account; the 85% figure (data/delta_case.json, A vs v3 full paths) is a different measurement.

## Pre-statement (written before the first run)

``` (written 17 Dec 2026 before this script was first run; not changed after results)

Label. Post-hoc what-if on the same retrospective period (17 Sep - 10 Dec 2026). The HEDGE alternative
(supervisor.admit's res["hedge_wings"]) was designed on 17 Dec 2026, after every study in this repo was run.

Order flow. The admission study's own P3 run: research/audit2/admission_flow.simulate(mk, "P3", study.windows(),
sup_check=True), unchanged (same $40k account, two B_stops bots, $3,000 budget, BTC +/-5% with IV +10 pts). Its 38
entry requests (research/audit2/out/admission_flow.json variants.P3.entry_requests) are the decisions measured here.
Check before reporting: the re-run's P3 requests must equal admission_flow.json's P3 requests (time, bot, admitted
size); otherwise nothing is reported. At each request supervisor.admit is run on the same book (as admission_flow's
sup_check does) and its full answer, including hedge_wings, is kept.

Three answers per request, counted at the decision hour (this is the narrower, decision-level version, NOT a
re-simulated path):
  U  unmanaged: the full requested 1.0 BTC (both sold legs).
  R  Sentinel REDUCE: the size P3 admitted (as in admission_flow).
  H  HEDGE: where supervisor.admit's decision is REDUCE or BLOCK and it returns hedge_wings, the order at
     hedge_wings["size"] (sold legs) plus every wing leg at its qty_btc; everywhere else the same as R.
Volume, per leg (delta_case.policy_row's units): contracts = size / 0.001, notional USD = size x spot. Fees per leg:
delta_case.leg_fee(rates, spot, premium, size) = min(0.0001 x spot, 0.035 x premium) x size, rates from
data/delta_case.json (no live fetch). Spot and option prices: the decision hour's spot (request "S") and recorded
MARK; wing legs at hedge_wings' model_price (Black-Scholes at the sold leg's IV), the price supervisor.admit uses.
Entry side only: exits, stops, settlement and the later path are not counted (holding wings would change later stops,
requests and sizes; that is not simulated).
Reported: U, R, H totals of contracts, notional and fees; H vs U and R vs U in %; H vs R; wing premium paid; how many
REDUCE/BLOCK answers had hedge_wings and how many of those kept the full 1.0 BTC; worst-case loss after the hedge
(hedge_wings stress_after) against the $3,000 budget, re-checked independently with study.scen_pnl on the same book.
For context only (different measurement): the "85% less option volume" figure is data/delta_case.json headline
(delta_case.py: policy_row A_unmanaged vs E_v3_tqe, full continuous paths, entry + stop exits, option_notional_usd).
```
