"""POST-HOC WHAT-IF: option volume and Delta fees if Sentinel's REDUCE/BLOCK answers took HEDGE (protective wings)
instead. Research only; writes research/audit2/out/hedge_volume.{json,md} and nothing else.

    .venv/bin/python research/audit2/hedge_volume.py

PRE-STATEMENT (written 17 Dec 2026 before this script was first run; not changed after results)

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
"""
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import admission_flow as af  # noqa: E402  (imports lib: cache-only market data)
import lib  # noqa: E402

import delta_case  # noqa: E402
import study  # noqa: E402
import supervisor  # noqa: E402

B = af.B
OUT_JSON = lib.OUT / "hedge_volume.json"
OUT_MD = lib.OUT / "hedge_volume.md"
PRE = __doc__.split("PRE-STATEMENT", 1)[1]


def sup_admit_full(positions, S0, t0, order):
    """admission_flow.sup_admit, but keeping supervisor.admit's whole answer (hedge_wings included)."""
    book = supervisor.Book(positions, S0, t0)
    scen, _ = supervisor.stress_set("admission", 0.05, 0.10)
    grid = [(s, v) for v in supervisor.GRID_V for s in supervisor.GRID_S]
    U, _ = book.unit_pnl(scen)
    Ug, _ = book.unit_pnl(grid)
    r = supervisor.admit(book, U, Ug, B, order, scen)
    out = {k: r[k] for k in ("allowed", "decision", "stress_before", "stress_full", "flags")}
    out["hedge_wings"] = r.get("hedge_wings")
    out["_positions"] = positions
    return out


def legs_volume(legs, S, rates):
    """legs: [(size_btc, price_usd)]; policy_row units per leg."""
    c = sum(s / 0.001 for s, _ in legs)
    n = sum(s * S for s, _ in legs)
    f = sum(delta_case.leg_fee(rates, S, p, s) for s, p in legs)
    return c, n, f


def main():
    t0 = time.time()
    OUT_MD.write_text("# Hedge volume what-if (PRE-STATED, not yet run)\n\n```" + PRE + "```\n")
    mk = study.Market(lib.common.DATA_END)
    W = study.windows()
    rates = json.loads((lib.ROOT / "data" / "delta_case.json").read_text())["fee_rates"]
    af.sup_admit = sup_admit_full
    r = af.simulate(mk, "P3", W, sup_check=True)
    rq = r["requests"]

    ref = json.loads((lib.OUT / "admission_flow.json").read_text())["requests"]["P3"]
    same = [(x["t"], x["bot"], x["admitted"]) for x in rq] == [(x["t"], x["bot"], x["admitted"]) for x in ref]
    if not same:
        raise SystemExit("re-run P3 requests differ from admission_flow.json: nothing reported")

    tot = {k: {"contracts": 0.0, "notional_usd": 0.0, "fees_usd": 0.0} for k in ("unmanaged", "reduce", "hedge")}
    rows, worst = [], []
    n_rb = n_hw = n_full = n_dec_mismatch = 0
    wing_prem = 0.0
    for x in rq:
        S, t = x["S"], x["t"]
        mC, mP = mk.mark(x["call"])[t], mk.mark(x["put"])[t]
        sa = x["supervisor_admit"]
        hw = sa["hedge_wings"]
        dec = sa["decision"]
        n_dec_mismatch += abs(sa["allowed"] - x["admitted"]) > af.INC + 1e-9
        u = legs_volume([(1.0, mC), (1.0, mP)], S, rates)
        rr = legs_volume([(x["admitted"], mC), (x["admitted"], mP)], S, rates)
        use = dec in ("REDUCE", "BLOCK") and hw is not None
        n_rb += dec in ("REDUCE", "BLOCK")
        row = {"utc": x["utc"], "bot": x["bot"], "S": S, "p3_admitted": x["admitted"], "supervisor_decision": dec,
               "supervisor_allowed": sa["allowed"], "stress_before": sa["stress_before"], "hedge_taken": use}
        if use:
            n_hw += 1
            n_full += hw["size"] >= af.REQ - 1e-9
            sw = hw["size"]
            h = legs_volume([(sw, mC), (sw, mP)] + [(L["qty_btc"], L["model_price"]) for L in hw["legs"]], S, rates)
            wing_prem += hw["premium_paid"]
            # independent re-check of the worst loss with study.scen_pnl (the engine's stress function) on the same book
            new = [{"kind": L["kind"], "K": L["K"], "settle": L["settle"], "qty": L["qty"], "last": L["mark"]}
                   for L in sa["_positions"]]
            o = af._choose(mk, next(b for b in af.BOTS if b["name"] == x["bot"]), t, S)
            o_legs = [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -sw, "last": mk.mark(o[k][1])[t]} for k in "CP"]
            w_legs = [{"kind": L["kind"], "K": L["K"], "settle": L["settle"], "qty": L["qty_btc"], "last": L["model_price"]}
                      for L in hw["legs"]]
            recheck = af.stress(np.asarray(study.scen_pnl(new + o_legs + w_legs, S, t)))
            worst.append({"utc": x["utc"], "bot": x["bot"], "size": sw, "width_pct": hw["width_pct"],
                          "stress_after_supervisor": hw["stress_after"], "stress_after_recheck": round(recheck, 2),
                          "premium_paid": hw["premium_paid"]})
            row.update(hedge_size=sw, hedge_width_pct=hw["width_pct"], hedge_stress_after=hw["stress_after"],
                       hedge_stress_recheck=round(recheck, 2), wing_legs=hw["legs"])
        else:
            h = rr
        for k, v in (("unmanaged", u), ("reduce", rr), ("hedge", h)):
            for j, f in enumerate(("contracts", "notional_usd", "fees_usd")):
                tot[k][f] += v[j]
        row.update(contracts={"U": u[0], "R": rr[0], "H": h[0]}, notional_usd={"U": round(u[1], 2), "R": round(rr[1], 2), "H": round(h[1], 2)},
                   fees_usd={"U": round(u[2], 4), "R": round(rr[2], 4), "H": round(h[2], 4)})
        rows.append(row)
    for k in tot:
        tot[k] = {"contracts": round(tot[k]["contracts"]), "notional_usd": round(tot[k]["notional_usd"], 2),
                  "fees_usd": round(tot[k]["fees_usd"], 2)}

    def pct(a, b):
        return round((a / b - 1) * 100, 2)
    cmp_ = {f: {"reduce_vs_unmanaged_pct": pct(tot["reduce"][f], tot["unmanaged"][f]),
                "hedge_vs_unmanaged_pct": pct(tot["hedge"][f], tot["unmanaged"][f]),
                "hedge_vs_reduce_pct": pct(tot["hedge"][f], tot["reduce"][f])} for f in ("contracts", "notional_usd", "fees_usd")}
    wmax_sup = max((w["stress_after_supervisor"] for w in worst), default=None)
    wmax_re = max((w["stress_after_recheck"] for w in worst), default=None)
    dc = json.loads((lib.ROOT / "data" / "delta_case.json").read_text())
    pol = {p["key"]: p for p in dc["policies"]}
    res = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "script": "research/audit2/hedge_volume.py",
           "label": "POST-HOC WHAT-IF on the same retrospective period (17 Sep - 10 Dec 2026); HEDGE designed 17 Dec 2026",
           "prestatement": PRE, "prestatement_sha256": hashlib.sha256(PRE.encode()).hexdigest(),
           "order_flow": "research/audit2/admission_flow.py P3 run (re-run, checked identical to out/admission_flow.json)",
           "order_flow_identical_to_admission_flow_json": same, "budget_usd": B, "fee_rates": rates,
           "requests": len(rq), "supervisor_reduce_or_block": n_rb, "with_hedge_wings_taken": n_hw,
           "hedges_keeping_full_1btc": n_full, "supervisor_vs_p3_size_mismatches": int(n_dec_mismatch),
           "totals": tot, "comparison": cmp_, "wing_premium_paid_usd": round(wing_prem, 2),
           "worst_loss_after_hedge": {"max_stress_after_supervisor_usd": wmax_sup, "max_stress_after_recheck_usd": wmax_re,
                                      "budget_usd": B, "all_within_budget_supervisor": all(w["stress_after_supervisor"] <= B + 1e-6 for w in worst),
                                      "all_within_budget_recheck": all(w["stress_after_recheck"] <= B + 0.01 for w in worst),
                                      "cases": worst},
           "context_85pct_figure": {"source": "data/delta_case.json via delta_case.py policy_row (full continuous paths)",
                                    "A_unmanaged_option_notional_usd": pol["A_unmanaged"]["option_notional_usd"],
                                    "E_v3_tqe_option_notional_usd": pol["E_v3_tqe"]["option_notional_usd"],
                                    "A_fees_usd": pol["A_unmanaged"]["delta_fees_usd"], "E_fees_usd": pol["E_v3_tqe"]["delta_fees_usd"],
                                    "note": "Different flow (A vs v3 with TQE/health lock), different measurement; not comparable 1:1."},
           "limits": ["Decision-level only: entry legs at the decision hour; exits, stops, settlement fees not counted.",
                      "The path is not re-simulated: holding wings would change later P&L, stops and requests.",
                      "Wing legs priced at supervisor.admit's Black-Scholes model price (sold leg's IV, no smile), not a recorded mark.",
                      "One 12-week window, one $40k account, two stylised bots; 38 requests."],
           "rows": rows, "runtime_s": round(time.time() - t0, 1)}
    OUT_JSON.write_text(json.dumps(res, indent=1))
    T, C = tot, cmp_
    md = ("# Hedge volume what-if (POST HOC: same 17 Sep - 10 Dec 2026 period; HEDGE designed 17 Dec 2026)\n\n"
          f"1. Flow: the {len(rq)} entry requests of research/audit2/admission_flow.py P3 (re-run identical); {n_rb} were REDUCE/BLOCK, "
          f"{n_hw} had hedge_wings and took HEDGE ({n_full} at the full 1.0 BTC). Entry legs only, decision-hour prices.\n"
          f"2. Option notional: unmanaged ${T['unmanaged']['notional_usd']:,.2f}, REDUCE ${T['reduce']['notional_usd']:,.2f} "
          f"({C['notional_usd']['reduce_vs_unmanaged_pct']:+.2f}%), HEDGE ${T['hedge']['notional_usd']:,.2f} ({C['notional_usd']['hedge_vs_unmanaged_pct']:+.2f}%); "
          f"contracts {T['unmanaged']['contracts']:,} / {T['reduce']['contracts']:,} / {T['hedge']['contracts']:,}.\n"
          f"3. Delta entry fees: unmanaged ${T['unmanaged']['fees_usd']:,.2f}, REDUCE ${T['reduce']['fees_usd']:,.2f} "
          f"({C['fees_usd']['reduce_vs_unmanaged_pct']:+.2f}%), HEDGE ${T['hedge']['fees_usd']:,.2f} ({C['fees_usd']['hedge_vs_unmanaged_pct']:+.2f}%); wing premium paid ${wing_prem:,.2f}.\n"
          f"4. Worst loss after hedge: max ${wmax_sup:,.2f} (supervisor) / ${wmax_re:,.2f} (study.scen_pnl re-check) vs the ${B:,.0f} budget.\n"
          "5. Limits: decision-level, path not re-simulated, wings at model price, one window/account; the 85% figure "
          "(data/delta_case.json, A vs v3 full paths) is a different measurement.\n\n"
          "## Pre-statement (written before the first run)\n\n```" + PRE + "```\n")
    OUT_MD.write_text(md)
    print(md)
    print("runtime", res["runtime_s"])


if __name__ == "__main__":
    main()
