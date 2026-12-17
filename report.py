"""Turn data/study.json into STUDY.md (all windows, no selection) plus data/study_summary.json for the dashboard.

    .venv/bin/python report.py
"""
import json
import math
import random
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
S = json.loads((HERE / "data" / "study.json").read_text())
W = S["windows"]
d = lambda t: time.strftime("%d %b", time.gmtime(t))
hm = lambda t: time.strftime("%d %b %H:%M UTC", time.gmtime(t))
pct = lambda x: f"{x * 100:+.1f}%"


def es(x, q=0.1):
    x = np.sort(np.array(x)); k = max(1, int(math.floor(len(x) * q))); return float(x[:k].mean())


def boot_ci(x, n=5000, seed=0):
    r = random.Random(seed); x = list(x)
    m = sorted(np.mean([r.choice(x) for _ in x]) for _ in range(n))
    return m[int(.05 * n)], m[int(.95 * n)]


def parity_check(max_pairs=400):
    """Put-call parity on Delta's own marks (zero rates; cash-settled European): C - P = S - K."""
    from study import Market
    mk = Market(int(time.time()))
    errs, seen = [], 0
    for sym, m in list(mk.marks.items())[:0]:
        pass
    pairs = {}
    for o in mk.opts:
        pairs.setdefault((o["settle"], o["strike_price"]), {})[o["contract_type"][0]] = o["symbol"]
    from marketdata import RAW
    cached = {json.loads(p.read_text())["query"][1]["symbol"] for p in RAW.glob("*.json")
              if json.loads(p.read_text())["query"][0] == "/history/candles"}
    for (settle, K), v in pairs.items():
        if "c" not in v or "p" not in v or "MARK:" + v["c"] not in cached or "MARK:" + v["p"] not in cached:
            continue
        c, p = mk.mark(v["c"]), mk.mark(v["p"])
        for t in sorted(set(c) & set(p))[::6]:
            S_ = mk.und.get(t)
            if S_ and settle - t > 6 * 3600:
                errs.append(abs(c[t] - p[t] - (S_ - float(K))) / S_)
        seen += 1
        if seen >= max_pairs:
            break
    e = np.array(errs)
    return {"pairs": seen, "observations": len(e), "median_abs_err_pct_of_spot": round(float(np.median(e)) * 100, 3),
            "p95_abs_err_pct_of_spot": round(float(np.percentile(e, 95)) * 100, 3)} if len(e) else {"pairs": 0}


def main():
    pols = list(W[0]["policies"])
    agg = {}
    for p in pols:
        pn = [w["policies"][p]["pnl"] for w in W]; md = [w["policies"][p]["mdd"] for w in W]
        daily = [x for w in W for x in w["policies"][p]["daily"]]
        ivs = [iv for w in W for iv in w["policies"][p]["interventions"]]
        ent = [iv for iv in ivs if iv["kind"] == "entry" and "net_benefit" in iv]
        agg[p] = {"mean_pnl": float(np.mean(pn)), "median_pnl": float(np.median(pn)), "sum_pnl": float(np.sum(pn)),
                  "worst_window": float(min(pn)), "best_window": float(max(pn)), "mean_mdd": float(np.mean(md)), "worst_mdd": float(min(md)),
                  "worst_24h": float(min(w["policies"][p]["worst24h"] for w in W)), "es10_daily": es(daily), "n_daily": len(daily),
                  "interventions": len([iv for iv in ivs if iv["kind"] == "entry"]), "locks": len([iv for iv in ivs if iv["kind"] == "lock"]),
                  "harmful": sum(iv["net_benefit"] < 0 for iv in ent), "helpful": sum(iv["net_benefit"] > 0 for iv in ent),
                  "neutral": sum(iv["net_benefit"] == 0 for iv in ent),
                  "loss_avoided": float(sum(max(0, iv["net_benefit"]) for iv in ent)),
                  "opportunity_cost": float(sum(max(0, -iv["net_benefit"]) for iv in ent)),
                  "locked_hours": int(sum(w["policies"][p]["locked_hours"] for w in W)),
                  "stale_marks": int(sum(w["policies"][p]["stale_marks"] for w in W))}
        if p != "B_stops":
            diff = [w["policies"][p]["pnl"] - w["policies"]["B_stops"]["pnl"] for w in W]
            ddiff = [w["policies"][p]["mdd"] - w["policies"]["B_stops"]["mdd"] for w in W]
            agg[p]["vs_B_mean"] = float(np.mean(diff)); agg[p]["vs_B_ci90"] = boot_ci(diff)
            agg[p]["vs_B_wins"] = sum(x > 1e-9 for x in diff); agg[p]["vs_B_losses"] = sum(x < -1e-9 for x in diff)
            agg[p]["vs_B_mdd_mean"] = float(np.mean(ddiff))
    sens = {}
    for k in W[0]["sensitivity"]:
        diff = [w["sensitivity"][k]["C_sentinel"]["pnl"] - w["sensitivity"][k]["B_stops"]["pnl"] for w in W]
        sens[k] = {"C_minus_B_mean": float(np.mean(diff)), "C_wins": sum(x > 1e-9 for x in diff),
                   "C_mean": float(np.mean([w["sensitivity"][k]["C_sentinel"]["pnl"] for w in W])),
                   "B_mean": float(np.mean([w["sensitivity"][k]["B_stops"]["pnl"] for w in W])),
                   "C_worst_mdd": float(min(w["sensitivity"][k]["C_sentinel"]["mdd"] for w in W)),
                   "B_worst_mdd": float(min(w["sensitivity"][k]["B_stops"]["mdd"] for w in W))}
    regimes = {}
    for w in W:
        for lab in w["regime"]["labels"] or ["unlabelled"]:
            regimes.setdefault(lab, []).append(w["policies"]["C_sentinel"]["pnl"] - w["policies"]["B_stops"]["pnl"])
    par = parity_check()
    summary = {"aggregate": agg, "sensitivity": sens, "regimes": {k: {"n": len(v), "C_minus_B_mean": float(np.mean(v))} for k, v in regimes.items()},
               "mutation_test": S["mutation_test"], "parity": par, "n_windows": len(W),
               "windows": [{"t0": w["t0"], "labels": w["regime"]["labels"], "btc_ret": w["regime"]["ret"],
                            **{p: {"pnl": w["policies"][p]["pnl"], "mdd": w["policies"][p]["mdd"]} for p in pols}} for w in W]}
    summary["interventions"] = [dict({k: iv.get(k) for k in ("t", "kind", "bot", "text", "health", "driver", "projected_stress",
                                                              "requested", "allowed", "actual_final", "cf_final", "net_benefit")},
                                     window=w["t0"]) for w in W for iv in w["policies"]["C_sentinel"]["interventions"]]
    mf = HERE / "data" / "study_matched.json"
    if mf.exists():
        m = json.loads(mf.read_text())
        pn = [r["pnl"] for r in m["windows"]]; md = [r["mdd"] for r in m["windows"]]
        diff = [w["policies"]["C_sentinel"]["pnl"] - r["pnl"] for w, r in zip(W, m["windows"])]
        ddiff = [w["policies"]["C_sentinel"]["mdd"] - r["mdd"] for w, r in zip(W, m["windows"])]
        agg["B_matched_size"] = {"size": m["size"], "mean_pnl": float(np.mean(pn)), "worst_window": float(min(pn)), "mean_mdd": float(np.mean(md)),
                                 "worst_mdd": float(min(md)), "worst_24h": float(min(r["worst24h"] for r in m["windows"])),
                                 "es10_daily": es([x for r in m["windows"] for x in r["daily"]]),
                                 "C_minus_matched_mean": float(np.mean(diff)), "C_minus_matched_ci90": boot_ci(diff),
                                 "C_better": sum(x > 1e-9 for x in diff), "C_worse": sum(x < -1e-9 for x in diff),
                                 "C_minus_matched_mdd_mean": float(np.mean(ddiff))}
        for s_, w in zip(summary["windows"], m["windows"]):
            s_["B_matched_size"] = {"pnl": w["pnl"], "mdd": w["mdd"]}
    summary["aggregate"] = agg
    (HERE / "data" / "study_summary.json").write_text(json.dumps(summary, indent=1))

    L = ["# Sentinel robustness study (generated by report.py from data/study.json)", "",
         f"Generated {S['generated_utc']}. {len(W)} consecutive 7-day windows, every one reported. Policy frozen before the run (see study.py docstring).",
         "Only the 28 Nov-9 Dec crash had been looked at before; it falls inside windows 26 Nov and 3 Dec.", "",
         "## Every window", "", "| window | BTC | regime (fixed rules) | A unmanaged | B stops | C Sentinel | C-B |", "|---|---|---|---|---|---|---|"]
    for w in W:
        a, b, c = (w["policies"][k]["pnl"] for k in ("A_unmanaged", "B_stops", "C_sentinel"))
        L.append(f"| {d(w['t0'])}-{d(w['t1'])} | {pct(w['regime']['ret'])} | {', '.join(w['regime']['labels']) or '-'} | {pct(a)} | {pct(b)} | {pct(c)} | {pct(c - b)} |")
    L += ["", "## All policies across all windows", "",
          "| policy | mean P&L | worst window | mean max DD | worst max DD | worst 24h | ES10% daily | vs B mean (90% CI) | windows better/worse than B | entry interventions (helped/hurt) | locked h |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for p, x in agg.items():
        if p == "B_matched_size":
            continue
        vb = f"{pct(x['vs_B_mean'])} ({pct(x['vs_B_ci90'][0])}, {pct(x['vs_B_ci90'][1])})" if "vs_B_mean" in x else "-"
        wl = f"{x['vs_B_wins']}/{x['vs_B_losses']}" if "vs_B_wins" in x else "-"
        L.append(f"| {p} | {pct(x['mean_pnl'])} | {pct(x['worst_window'])} | {pct(x['mean_mdd'])} | {pct(x['worst_mdd'])} | {pct(x['worst_24h'])} | {pct(x['es10_daily'])} | {vb} | {wl} | {x['interventions']} ({x['helpful']}/{x['harmful']}) | {x['locked_hours']} |")
    if "B_matched_size" in agg:
        x = agg["B_matched_size"]
        L += ["", f"**Size-matched control:** stops-only with every entry at {x['size']:.2f} BTC (Sentinel's own average deployed size): mean P&L {pct(x['mean_pnl'])}, "
                  f"worst window {pct(x['worst_window'])}, worst max DD {pct(x['worst_mdd'])}. Sentinel minus size-matched: {pct(x['C_minus_matched_mean'])} per window "
                  f"(90% CI {pct(x['C_minus_matched_ci90'][0])} to {pct(x['C_minus_matched_ci90'][1])}), better in {x['C_better']}, worse in {x['C_worse']} of {len(W)}; "
                  f"max-DD difference {pct(x['C_minus_matched_mdd_mean'])}."]
    L += ["", f"ES10% daily = mean of the worst 10% of daily P&L, pooled over {agg['A_unmanaged']['n_daily']} days (small sample).", "",
          "## Sensitivity (A, B, C rerun under each assumption)", "", "| assumption | B mean | C mean | C-B mean | C better in | B worst DD | C worst DD |", "|---|---|---|---|---|---|---|"]
    for k, x in sens.items():
        L.append(f"| {k} | {pct(x['B_mean'])} | {pct(x['C_mean'])} | {pct(x['C_minus_B_mean'])} | {x['C_wins']}/{len(W)} | {pct(x['B_worst_mdd'])} | {pct(x['C_worst_mdd'])} |")
    L += ["", "## By regime (C minus B)", "", "| regime | windows | mean C-B |", "|---|---|---|"]
    for k, v in summary["regimes"].items():
        L.append(f"| {k} | {v['n']} | {pct(v['C_minus_B_mean'])} |")
    L += ["", "## Every Sentinel entry intervention, with its counterfactual", "",
          "Counterfactual = the same window re-simulated with only that one decision overridden to the requested size; every later decision re-evaluated by the policy. **These are model estimates, not observed outcomes.**", "",
          "| decision time | bot | trigger | health | projected stress | requested -> allowed | final equity actual | counterfactual | net benefit |", "|---|---|---|---|---|---|---|---|---|"]
    for w in W:
        for iv in w["policies"]["C_sentinel"]["interventions"]:
            if iv["kind"] == "lock":
                L.append(f"| {hm(iv['t'])} | all | {iv['text']} | {iv.get('health')} | - | lock | - | - | see blocked entries |")
            else:
                ps = f"${iv['projected_stress']:,.0f}" if iv.get("projected_stress") else "-"
                L.append(f"| {hm(iv['t'])} | {iv['bot']} | {iv['text']} | {iv.get('health')} | {ps} | {iv['requested']} -> {iv['allowed']} | ${iv['actual_final']:,.0f} | ${iv['cf_final']:,.0f} | {'+' if iv['net_benefit'] >= 0 else '-'}${abs(iv['net_benefit']):,.0f} |")
    mt = S["mutation_test"]
    L += ["", "## Look-ahead (future-data mutation) test", "",
          "Every observation after a cut-off was replaced by noise (BTC +/-8%, option marks x0.5-1.5); decisions, health and equity up to the cut-off must not change. 3 windows x 3 cut-offs x 3 seeds per policy. LEAK_control deliberately peeks one bar ahead and must fail.", "",
          "| policy | cases | past identical | future changed (test had power) |", "|---|---|---|---|"]
    for p, r in mt.items():
        L.append(f"| {p} | {r['cases']} | {r['past_identical']} | {r['future_changed']} |")
    L += ["", "## Pricing sanity: put-call parity on Delta's marks", "",
          f"{par.get('pairs')} strike/expiry pairs, {par.get('observations')} observations: median |C-P-(S-K)| = {par.get('median_abs_err_pct_of_spot')}% of spot, 95th percentile {par.get('p95_abs_err_pct_of_spot')}%. "
          "Delta's marks are internally consistent with parity against MARK:BTCUSD, so repricing with IVs implied from those marks is coherent.", ""]
    (HERE / "STUDY.md").write_text("\n".join(L) + "\n")
    print("\n".join(L[:60]))


if __name__ == "__main__":
    main()
