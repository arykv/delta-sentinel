"""Sentinel v3 (Trade Quality Engine) evaluated once, after freezing. Five policies plus cash, side by side.

  A unmanaged | B per-bot stops | C Sentinel v2 (fair sharing + scaled stops) | D stops at a fixed 0.22 BTC
  E Sentinel v3 = v2 + Trade Quality Engine (tqe.py) | cash at 0%.
Labels (read before quoting any number):
  * 12 weeks 17 Sep - 10 Dec: RETROSPECTIVE, NOT BLIND. v3's parameters were fixed before this run (tqe.py docstring,
    git history), but the period was known when v3 was designed, and v1/v2 were developed on it.
  * Fresh window 10 Dec 12:00 UTC -> latest data minus 2 days: never used for any design decision. Tiny.
  * D's 0.22 BTC was chosen with hindsight (Sentinel v1's average size); it is a challenge, not a deployable rule.
    .venv/bin/python study_v3.py      # writes data/study_v3.json
"""
import json
import math
import time
from pathlib import Path

import numpy as np

import study

HERE = Path(__file__).parent
V2 = dict(study.POLICIES["C_sentinel"], fair=True, stop_scaled=True)
POL = {
    "A_unmanaged": study.POLICIES["A_unmanaged"],
    "B_stops": study.POLICIES["B_stops"],
    "C_v2": V2,
    "D_fixed_0.22": dict(stops=True, size=0.22),
    "E_v3_tqe": dict(V2, tqe=True),
}
KEYS = ("pnl", "mdd", "worst24h", "final", "locked_hours")


def summary(rows, n):
    p = np.array([r[n]["pnl"] for r in rows]) * 100
    d = np.concatenate([r[n]["daily"] for r in rows]) * 100
    return {"mean_week_pct": round(float(p.mean()), 2), "sum_of_weeks_pct": round(float(p.sum()), 2),
            "worst_week_pct": round(float(p.min()), 2), "best_week_pct": round(float(p.max()), 2),
            "weeks_positive": int((p > 0).sum()), "worst_mdd_pct": round(min(r[n]["mdd"] for r in rows) * 100, 2),
            "worst_24h_pct": round(min(r[n]["worst24h"] for r in rows) * 100, 2),
            "es10_daily_pct": round(study.es(d, 0.10), 2)}


def paired(rows, a, b, seed=0):
    d = np.array([r[a]["pnl"] - r[b]["pnl"] for r in rows]) * 100
    rng = np.random.default_rng(seed)
    boots = d[rng.integers(0, len(d), (10_000, len(d)))].mean(1)
    return {"mean_pp": round(float(d.mean()), 2), "ci90_pp": [round(float(np.percentile(boots, 5)), 2),
                                                              round(float(np.percentile(boots, 95)), 2)],
            "better": int((d > 1e-9).sum()), "worse": int((d < -1e-9).sum()), "same": int((abs(d) <= 1e-9).sum())}


def forecast_check(mk, logs):
    """Was the premium's implied vol or the frozen forecast closer to the vol that followed? Evaluation only."""
    t_sorted = np.array(sorted(mk.und)); c = np.array([mk.und[x] for x in t_sorted])
    r = np.diff(np.log(c)); pos = {int(x): k - 1 for k, x in enumerate(t_sorted)}
    out = []
    for q in logs:
        if "forecast_vol" not in q:
            continue
        i, h = pos[q["t"]], q["hours_to_expiry"]
        if i + h >= len(r):
            continue
        rv = math.sqrt(float((r[i + 1:i + 1 + h] ** 2).sum()) * 8760 / h)
        out.append((q["forecast_vol"], q["implied_vol"], rv))
    if not out:
        return {}
    f, iv, rv = map(np.array, zip(*out))
    ql = lambda hat: float(np.mean(rv ** 2 / hat ** 2 - np.log(rv ** 2 / hat ** 2) - 1))
    return {"n": len(out), "mean_forecast_vol": round(float(f.mean()), 3), "mean_implied_vol": round(float(iv.mean()), 3),
            "mean_realised_vol": round(float(rv.mean()), 3), "qlike_forecast": round(ql(f), 4),
            "qlike_implied": round(ql(iv), 4), "share_iv_above_realised": round(float((iv > rv).mean()), 3)}


def mutation(windows, cuts_per=3, seeds=(1, 2)):
    res = {"cases": 0, "past_identical": 0}
    base = study.Market(int(time.time()))
    for t0, t1 in windows:
        a = study.simulate(base, t0, t1, POL["E_v3_tqe"])
        for c in range(1, cuts_per + 1):
            cut = t0 + c * study.DAY + 12 * study.HOUR
            for s in seeds:
                mk = study.Market(int(time.time())); mk.mutate(cut, s)
                b = study.simulate(mk, t0, t1, POL["E_v3_tqe"])
                past = lambda r: ([d for d in r["decisions"] if d["t"] <= cut],
                                  [(x["equity"], x["locked"]) for x in r["timeline"] if x["t"] <= cut])
                res["cases"] += 1; res["past_identical"] += past(a) == past(b)
    return res


def main():
    t_start = time.time()
    mk = study.Market(int(time.time())); hc = {}
    frozen = json.loads((HERE / "data" / "study.json").read_text())
    same = all(abs(study.simulate(mk, w["t0"], w["t1"], study.POLICIES[n], health_cache=hc)["final"]
                   - w["policies"][n]["final"]) < 1e-6 for w in frozen["windows"] for n in ("B_stops", "C_sentinel"))
    print("frozen v1 policies identical:", same, flush=True)
    t_fresh0 = study.ts("2026-12-10") + 12 * study.HOUR
    t_fresh1 = max(mk.und) - 2 * study.DAY
    wins = ([("crash 28 Nov-9 Dec", study.ts("2026-11-28"), study.ts("2026-12-09"))]
            + [(time.strftime("%d %b", time.gmtime(a)), a, b) for a, b in study.windows()]
            + [("FRESH " + time.strftime("%d %b %H:%M", time.gmtime(t_fresh0)) + " - "
                + time.strftime("%d %b %H:%M", time.gmtime(t_fresh1)), t_fresh0, t_fresh1)])
    rows, logs = [], []
    for label, t0, t1 in wins:
        r = {"window": label, "t0": t0, "t1": t1}
        for n, pol in POL.items():
            x = study.simulate(mk, t0, t1, pol, health_cache=hc)
            r[n] = {k: x[k] for k in KEYS} | {"daily": x["daily"]}
            if n == "E_v3_tqe":
                r[n]["tqe_log"] = x["tqe_log"]
                r[n]["quality_skips"] = [iv for iv in x["interventions"] if iv["kind"] == "quality"]
                if not label.startswith("crash"):
                    logs += x["tqe_log"]
        rows.append(r)
        print(label, " ".join(f"{n.split('_')[0]} {r[n]['pnl']:+.2%}" for n in POL),
              f"| TQE {sum(q['decision'] == 'APPROVE' for q in r['E_v3_tqe']['tqe_log'])} approve "
              f"{sum(q['decision'] == 'SKIP' for q in r['E_v3_tqe']['tqe_log'])} skip", flush=True)
    weeks = rows[1:-1]
    out = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "doc": __doc__,
           "frozen_v1_identical": same, "policies": {k: {a: b for a, b in v.items()} for k, v in POL.items()},
           "cash_pct": 0.0,
           "twelve_weeks_retrospective": {n: summary(weeks, n) for n in POL},
           "E_vs_C_v2": paired(weeks, "E_v3_tqe", "C_v2"), "E_vs_D": paired(weeks, "E_v3_tqe", "D_fixed_0.22"),
           "E_vs_B": paired(weeks, "E_v3_tqe", "B_stops"),
           "crash": {n: {k: rows[0][n][k] for k in KEYS} for n in POL},
           "fresh": {"window": rows[-1]["window"], **{n: {k: rows[-1][n][k] for k in KEYS} for n in POL},
                     "tqe_log": rows[-1]["E_v3_tqe"]["tqe_log"]},
           "tqe_decisions": {"assessed": len(logs), "approve": sum(q["decision"] == "APPROVE" for q in logs),
                             "skip_price": sum(q["decision"] == "SKIP" and "unreliable" not in q["reason"] for q in logs),
                             "skip_unreliable": sum("unreliable" in q.get("reason", "") for q in logs)},
           "forecast_check": forecast_check(mk, logs),
           "windows": rows}
    print("mutation test running", flush=True)
    out["mutation_test_E"] = mutation(study.windows()[:3])
    out["seconds"] = round(time.time() - t_start)
    (HERE / "data" / "study_v3.json").write_text(json.dumps(out))
    print(json.dumps({k: out[k] for k in ("twelve_weeks_retrospective", "E_vs_C_v2", "E_vs_D", "E_vs_B", "crash",
                                          "tqe_decisions", "forecast_check", "mutation_test_E")}, indent=1))
    print("fresh", json.dumps({n: round(out["fresh"][n]["pnl"] * 100, 2) for n in POL}))


if __name__ == "__main__":
    main()
