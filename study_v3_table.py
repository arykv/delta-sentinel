"""The final comparison table for v3 and the playbook's baselines (evaluation only: no v1/v2/v3 policy, parameter or
historical outcome changes). Same 12 weeks, capital, bots, signals, marks, fills (+1 h) and 1.5% cost for every row.

Policies: the five study_v3 policies (A, B, C = v2 rules only, D = fixed 0.22 BTC, E = v3 full) plus baselines added
16 Dec after v3's result was known (labelled so):
  T_drawdown      stops + lock new entries after a 5% account drawdown (the v1 study's simple rule)
  G_drawdown_only the same 5% drawdown lock without stops
  F_vol_target    scaled stops; size = reference vol / trailing 7-day realised vol, 0.1 to 1.0 in 0.1 steps. The
                  reference (median 7-day realised vol, 8 Apr - 16 Sep 2026) is set on pre-study data only.
  H_matched_v3    scaled stops at a constant size equal to v3's average accepted size per request (HINDSIGHT, like 0.22)
Per policy: net return, max drawdown, worst week/day/24 h, requested vs accepted volume, average BTC held, time in
the market, time locked, over-budget admissions (book stress rebuilt from positions at the decision bar), hours over
budget after admission and what started each breach (a fill or market movement), longest time under water.
For v3: every Trade Quality Engine decision with the trade's realised standalone P&L at 1 BTC (the same fill, stop and
settlement rules, ignoring the rest of the book): gains missed on skipped trades next to losses avoided.
Weekly P&L of A-E must equal data/study_v3.json exactly (checked).
    .venv/bin/python study_v3_table.py      # writes data/study_v3_table.json
"""
import json
import math
import time
from pathlib import Path

import numpy as np

import study
import study_v3
from audit_gate import book_loss
from replay2 import BOTS, SLEEVE
from study import BUDGET, HOUR, ts

HERE = Path(__file__).parent


def ref_vol(mk):
    """Median trailing 7-day realised vol (annualised) over 8 Apr - 16 Sep 2026: pre-study data only."""
    t = np.array(sorted(mk.und)); c = np.array([mk.und[x] for x in t]); r = np.diff(np.log(c))
    vals = [math.sqrt(float((r[i - 167:i + 1] ** 2).mean()) * 8760) for i in range(168, len(r))
            if ts("2026-04-08") <= t[i + 1] < ts("2026-09-17")]
    return float(np.median(vals))


def choose(mk, spec, t, S):
    """Same rule as study.simulate's choose()."""
    by = {}
    for o in mk.opts:
        if o["settle"] - t >= spec["min"] * HOUR and o["launch"] <= t:
            by.setdefault(o["settle"], {}).setdefault(o["contract_type"][0].upper(), {})[float(o["strike_price"])] = o["symbol"]
    by = {s: v for s, v in by.items() if "C" in v and "P" in v}
    if not by:
        return None
    settle = min(by, key=lambda s: abs(s - t - spec["tenor"] * HOUR))
    kc = min(by[settle]["C"], key=lambda k: abs(k - S * (1 + spec["otm"])))
    kp = min(by[settle]["P"], key=lambda k: abs(k - S * (1 - spec["otm"])))
    return {"settle": settle, "C": (kc, by[settle]["C"][kc]), "P": (kp, by[settle]["P"][kp])}


def standalone(mk, t, spec, size=1.0, cost=0.015, stop="scaled"):
    """Realised P&L of one bot entry decided at t, alone on its $20k sleeve, run to settlement: fill at t+1 h at
    mark - cost, hourly marks, trailing stop ("scaled" as v2/v3, "plain" 10% of the sleeve as v1/B/D, or None) filled
    one hour later at mark + cost, modeled margin call, settlement at the BTC mark."""
    o = choose(mk, spec, t, mk.und[t])
    tf = t + HOUR
    if not o or not all(mk.mark(o[k][1]).get(tf) for k in "CP"):
        return None
    legs = [{"sym": o[k][1], "kind": k, "K": o[k][0], "qty": -size, "last": mk.mark(o[k][1])[tf]} for k in "CP"]
    cash = SLEEVE + sum(-L["qty"] * L["last"] * (1 - cost) for L in legs)
    peak, pend, h = SLEEVE, None, tf
    while legs:
        if h > tf:
            if h >= o["settle"]:
                Ss = mk.und.get(o["settle"], mk.und.get(h))
                cash += sum(L["qty"] * (max(0, Ss - L["K"]) if L["kind"] == "C" else max(0, L["K"] - Ss)) for L in legs)
                break
            for L in legs:
                L["last"] = mk.mark(L["sym"]).get(h, L["last"])
            if pend and h >= pend:
                cash += sum(L["qty"] * L["last"] * (1 + cost) for L in legs); break
        eq = cash + sum(L["qty"] * L["last"] for L in legs)
        peak = max(peak, eq)
        if stop and pend is None and eq < (peak - 0.1 * peak * size if stop == "scaled" else 0.9 * peak):
            pend = h + HOUR
        if eq < 0.5 * 0.10 * mk.und.get(h, mk.und[t]) * sum(abs(L["qty"]) for L in legs):
            cash += sum(L["qty"] * L["last"] * (1 + 3 * cost) for L in legs); break
        h += HOUR
    return round(cash - SLEEVE, 2)


def window_stats(mk, t0, t1, pol, hc):
    r = study.simulate(mk, t0, t1, pol, health_cache=hc, detail=True)
    rows = {x["t"]: x for x in r["timeline"]}
    el = [x for x in r["timeline"] if x["t"] < t1]
    ents = [d for d in r["decisions"] if d["action"] == "enter"]
    eq = np.array([x["equity"] for x in el]); peak = np.maximum.accumulate(np.concatenate([[2 * SLEEVE], eq]))[1:]
    under, longest = 0, 0
    for e, p in zip(eq, peak):
        under = under + 1 if e < p - 1e-6 else 0
        longest = max(longest, under)
    over = [x["stress"] > BUDGET for x in el]
    starts = {"fill": 0, "market": 0}
    for k in range(len(el)):
        if over[k] and (k == 0 or not over[k - 1]):
            prev = {L["sym"] for b in el[k - 1]["bots"] for L in b["legs"]} if k else set()
            now = {L["sym"] for b in el[k]["bots"] for L in b["legs"]}
            starts["fill" if now - prev else "market"] += 1
    out = {"pnl": r["pnl"], "mdd": r["mdd"], "worst24h": r["worst24h"], "worst_day": min(r["daily"]) if r["daily"] else 0.0,
           "requests": len(ents), "accepted_btc": round(sum(d["size"] for d in ents), 2),
           "full": sum(d["size"] == 1.0 for d in ents), "reduced": sum(0 < d["size"] < 1.0 for d in ents),
           "held": sum(d["size"] == 0 for d in ents), "hours": len(el),
           "btc_hours": round(sum(max((abs(L["qty"]) for L in b["legs"]), default=0.0) for x in el for b in x["bots"]), 2),
           "hours_in_market": sum(1 for x in el if any(b["legs"] for b in x["bots"])),
           "hours_locked": sum(1 for x in el if x["locked"]), "hours_over_budget": sum(over),
           "breach_starts": starts, "peak_stress": max(x["stress"] for x in el), "longest_under_water_h": longest,
           "admissions": 0, "over_budget_admissions": 0, "max_admitted_stress": 0.0}
    by_t = {}
    for d in ents:
        if d["size"] > 0:
            by_t.setdefault(d["t"], []).append(d)
    for t, ds in sorted(by_t.items()):
        book = [dict(L) for b in rows[t]["bots"] for L in b["legs"]]
        for d in ds:          # same-bar admissions are checked together (v2/v3 share the budget pro rata)
            nxt = rows.get(t + HOUR)
            book += [dict(L) for b in (nxt["bots"] if nxt else []) if b["name"] == d["bot"] for L in b["legs"]]
        loss = book_loss(book, mk.und[t], t, mk, t)
        out["admissions"] += len(ds)
        out["max_admitted_stress"] = max(out["max_admitted_stress"], round(loss, 2))
        out["over_budget_admissions"] += len(ds) if loss > BUDGET + 1e-6 else 0
    return out, r


def aggregate(ws):
    p = np.array([w["pnl"] for w in ws]) * 100
    tot = lambda k: sum(w[k] for w in ws)
    return {"mean_week_pct": round(float(p.mean()), 2), "sum_of_weeks_pct": round(float(p.sum()), 2),
            "worst_week_pct": round(float(p.min()), 2), "best_week_pct": round(float(p.max()), 2),
            "weeks_up_flat_down": [int((p > 1e-9).sum()), int((abs(p) <= 1e-9).sum()), int((p < -1e-9).sum())],
            "worst_mdd_pct": round(min(w["mdd"] for w in ws) * 100, 2), "worst_day_pct": round(min(w["worst_day"] for w in ws) * 100, 2),
            "worst_24h_pct": round(min(w["worst24h"] for w in ws) * 100, 2),
            "requests": int(tot("requests")), "accepted_btc": round(tot("accepted_btc"), 2),
            "avg_size_per_request": round(tot("accepted_btc") / max(1, tot("requests")), 3),
            "full": int(tot("full")), "reduced": int(tot("reduced")), "held": int(tot("held")),
            "hours": int(tot("hours")), "avg_btc_held": round(tot("btc_hours") / tot("hours"), 3),
            "pct_hours_in_market": round(100 * tot("hours_in_market") / tot("hours"), 1),
            "pct_hours_locked": round(100 * tot("hours_locked") / tot("hours"), 1),
            "hours_over_budget": int(tot("hours_over_budget")),
            "breach_starts": {k: int(sum(w["breach_starts"][k] for w in ws)) for k in ("fill", "market")},
            "peak_stress": round(max(w["peak_stress"] for w in ws), 1),
            "longest_under_water_h": int(max(w["longest_under_water_h"] for w in ws)),
            "admissions": int(tot("admissions")), "over_budget_admissions": int(tot("over_budget_admissions")),
            "max_admitted_stress": max(w["max_admitted_stress"] for w in ws)}


def main():
    t_start = time.time()
    mk = study.Market(int(time.time())); hc = {}
    ref = json.loads((HERE / "data" / "study_v3.json").read_text())
    ref_weeks = ref["windows"][1:-1]
    W = study.windows()
    rv = ref_vol(mk)
    pols = dict(study_v3.POL)
    pols["T_drawdown"] = study.POLICIES["T_drawdown"]
    pols["G_drawdown_only"] = dict(stops=False, ddthr=0.05)
    pols["F_vol_target"] = dict(stops=True, stop_scaled=True, voltarget=round(rv, 4))
    out = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "doc": __doc__, "budget": BUDGET,
           "vol_target_reference": round(rv, 4), "matches_study_v3": True, "policies": {}, "weekly_pct": {}}
    runs = {}

    def run(n, pol):
        ws = []
        for k, (t0, t1) in enumerate(W):
            w, r = window_stats(mk, t0, t1, pol, hc)
            if n in study_v3.POL and abs(w["pnl"] - ref_weeks[k][n]["pnl"]) > 1e-9:
                out["matches_study_v3"] = False
                print("MISMATCH", n, k, w["pnl"], ref_weeks[k][n]["pnl"], flush=True)
            ws.append(w); runs[(n, k)] = r
        out["policies"][n] = aggregate(ws)
        out["policies"][n]["definition"] = {k: v for k, v in pol.items()}
        out["weekly_pct"][n] = [round(w["pnl"] * 100, 4) for w in ws]
        print(n, json.dumps(out["policies"][n]), flush=True)

    for n, pol in pols.items():
        run(n, pol)
    m = round(out["policies"]["E_v3_tqe"]["avg_size_per_request"], 2)
    run("H_matched_v3", dict(stops=True, stop_scaled=True, size=max(0.01, m)))

    # v3's decisions, one by one, with the realised standalone outcome of the same trade at 1 BTC
    spec = {b["name"]: b for b in BOTS}
    dec = []
    for k, (t0, t1) in enumerate(W):
        for q in runs[("E_v3_tqe", k)]["tqe_log"]:
            dec.append({"t": q["t"], "bot": q["bot"], "decision": q["decision"], "expected_pnl": q.get("expected_pnl"),
                        "implied_vol": q.get("implied_vol"), "forecast_vol": q.get("forecast_vol"), "p_loss": q.get("p_loss"),
                        "reason": q.get("reason"), "realised_pnl_1btc": standalone(mk, q["t"], spec[q["bot"]])})
    ok = [d for d in dec if d["realised_pnl_1btc"] is not None]
    ap = [d["realised_pnl_1btc"] for d in ok if d["decision"] == "APPROVE"]
    sk = [d["realised_pnl_1btc"] for d in ok if d["decision"] == "SKIP"]
    ex = np.array([d["expected_pnl"] for d in ok]); re = np.array([d["realised_pnl_1btc"] for d in ok])
    out["v3_decisions"] = dec
    out["v3_tradeoff"] = {
        "assessed": len(dec), "priced": len(ok),
        "approved": {"n": len(ap), "won": sum(x > 0 for x in ap), "lost": sum(x <= 0 for x in ap), "sum_usd": round(sum(ap), 2)},
        "skipped": {"n": len(sk), "would_have_won": sum(x > 0 for x in sk), "would_have_lost": sum(x <= 0 for x in sk),
                    "gains_missed_usd": round(sum(x for x in sk if x > 0), 2),
                    "losses_avoided_usd": round(-sum(x for x in sk if x <= 0), 2), "net_avoided_usd": round(-sum(sk), 2)},
        "all_trades_sum_usd": round(float(re.sum()), 2),
        "sign_agreement": round(float(((ex > 0) == (re > 0)).mean()), 3),
        "corr_expected_vs_realised": round(float(np.corrcoef(ex, re)[0, 1]), 3)}
    p_e = np.array(out["weekly_pct"]["E_v3_tqe"])
    boots = p_e[np.random.default_rng(0).integers(0, len(p_e), (10_000, len(p_e)))].mean(1)
    out["E_vs_cash"] = {"mean_pp": round(float(p_e.mean()), 2), "ci90_pp": [round(float(np.percentile(boots, 5)), 2),
                                                                           round(float(np.percentile(boots, 95)), 2)]}
    out["paired_vs_E"] = {}
    for n in out["weekly_pct"]:
        if n == "E_v3_tqe":
            continue
        d = p_e - np.array(out["weekly_pct"][n])
        b = d[np.random.default_rng(0).integers(0, len(d), (10_000, len(d)))].mean(1)
        out["paired_vs_E"][n] = {"mean_pp": round(float(d.mean()), 2), "ci90_pp": [round(float(np.percentile(b, 5)), 2),
                                 round(float(np.percentile(b, 95)), 2)], "E_better": int((d > 1e-9).sum()),
                                 "E_worse": int((d < -1e-9).sum()), "same": int((abs(d) <= 1e-9).sum())}
    out["seconds"] = round(time.time() - t_start)
    (HERE / "data" / "study_v3_table.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: out[k] for k in ("matches_study_v3", "vol_target_reference", "v3_tradeoff", "E_vs_cash", "seconds")}, indent=1))


if __name__ == "__main__":
    main()
