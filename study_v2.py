"""Sentinel v2 fixes, tested and labelled honestly.

Two design fixes for flaws found in the frozen 12-week study (study.py). Both are opt-in policy keys in simulate();
the frozen policies are unchanged, and check 0 below proves it.
  * fair        : bots asking at the same bar share the stress budget with one common scale (pro rata), so the
                  outcome cannot depend on which bot is checked first.
  * stop_scaled : the trailing stop distance scales with the position (0.6 BTC stops at the same adverse BTC move as
                  1 BTC). Before, a fixed 10%-of-sleeve stop fired later on a smaller position (the crash-window flaw).
No threshold, budget or parameter was chosen by looking at results: both fixes have no free parameter.

What each number is:
  0. frozen check   : C_sentinel and B_stops re-run must equal data/study.json exactly.
  1. order check    : bots reversed. A structural property (should be exactly 0 for v2), not a performance claim.
  2. the 12 weeks   : POST-HOC / IN-SAMPLE. The flaws were found on these weeks, so any gain here is not evidence.
  3. fresh window   : 10 Dec 12:00 -> latest full day, never used for any design decision. Small: a mechanism check.
    .venv/bin/python study_v2.py      # writes data/study_v2.json and STUDY_V2.md
"""
import json
import time
from pathlib import Path

import numpy as np

import study

HERE = Path(__file__).parent
V2 = {
    "B_stops": study.POLICIES["B_stops"],
    "C_sentinel": study.POLICIES["C_sentinel"],
    "V2_fair": dict(study.POLICIES["C_sentinel"], fair=True),
    "V2_scaled_stops": dict(study.POLICIES["C_sentinel"], stop_scaled=True),
    "V2_both": dict(study.POLICIES["C_sentinel"], fair=True, stop_scaled=True),
}
KEYS = ("pnl", "mdd", "worst24h", "final", "locked_hours")


def summary(rows, name):
    p = np.array([r[name]["pnl"] for r in rows]) * 100
    d = np.concatenate([r[name]["daily"] for r in rows]) * 100
    return {"mean_week_pct": round(float(p.mean()), 2), "worst_week_pct": round(float(p.min()), 2),
            "worst_mdd_pct": round(min(r[name]["mdd"] for r in rows) * 100, 2),
            "worst_24h_pct": round(min(r[name]["worst24h"] for r in rows) * 100, 2),
            "es10_daily_pct": round(study.es(d, 0.10), 2)}


def main():
    mk = study.Market(int(time.time())); hc = {}
    frozen = json.loads((HERE / "data" / "study.json").read_text())
    out = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "doc": __doc__, "policies": V2}
    # 0. frozen check
    same = all(abs(study.simulate(mk, w["t0"], w["t1"], study.POLICIES[n], health_cache=hc)["final"]
                   - w["policies"][n]["final"]) < 1e-6 for w in frozen["windows"] for n in ("B_stops", "C_sentinel"))
    out["frozen_identical"] = same
    print("frozen policies identical:", same, flush=True)
    wins = [("crash 28 Nov-9 Dec", study.ts("2026-11-28"), study.ts("2026-12-09"))] + \
           [(time.strftime("%d %b", time.gmtime(a)), a, b) for a, b in study.windows()]
    rows = []
    for label, t0, t1 in wins:
        r = {"window": label}
        for n, pol in V2.items():
            x = study.simulate(mk, t0, t1, pol, health_cache=hc)
            r[n] = {k: x[k] for k in KEYS} | {"daily": x["daily"]}
        # 1. order check: same window with the bots reversed
        base = study.BOTS
        study.BOTS = base[::-1]
        try:
            for n in ("C_sentinel", "V2_both"):
                x = study.simulate(mk, t0, t1, V2[n], health_cache=hc)
                r[n]["pnl_bots_reversed"] = x["pnl"]
        finally:
            study.BOTS = base
        rows.append(r)
        print(label, {n: f"{r[n]['pnl']:+.2%}" for n in V2}, "| reversed C",
              f"{r['C_sentinel']['pnl_bots_reversed']:+.2%}", "V2", f"{r['V2_both']['pnl_bots_reversed']:+.2%}", flush=True)
    weeks = rows[1:]
    out["crash"] = {n: {k: rows[0][n][k] for k in KEYS} for n in V2}
    out["twelve_weeks_post_hoc"] = {n: summary(weeks, n) for n in V2}
    diff = np.array([w["V2_both"]["pnl"] - w["C_sentinel"]["pnl"] for w in weeks]) * 100
    out["v2_minus_c_per_week_pp"] = {"mean": round(float(diff.mean()), 2), "better": int((diff > 1e-9).sum()),
                                     "worse": int((diff < -1e-9).sum()), "same": int((abs(diff) <= 1e-9).sum())}
    out["order_sensitivity_pp"] = {n: round(max(abs(w[n]["pnl_bots_reversed"] - w[n]["pnl"]) for w in rows) * 100, 3)
                                   for n in ("C_sentinel", "V2_both")}
    # 3. fresh window after the study
    t0 = study.ts("2026-12-10") + 12 * study.HOUR
    last = max(mk.und)
    t1 = last - 2 * study.DAY                      # simulate looks up to 2 days past t1 for settlement prices
    fresh = {}
    if t1 - t0 >= 2 * study.DAY:
        for n, pol in V2.items():
            try:
                x = study.simulate(mk, t0, t1, pol, health_cache=hc)
                fresh[n] = {k: x[k] for k in KEYS} | {"stale_marks": x["stale_marks"]}
            except Exception as e:                       # report, never hide
                fresh[n] = {"error": repr(e)}
    out["fresh_window"] = {"from_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(t0)),
                           "to_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(t1)), "results": fresh}
    out["windows"] = [{k: v for k, v in r.items()} for r in rows]
    (HERE / "data" / "study_v2.json").write_text(json.dumps(out))
    print(json.dumps({k: out[k] for k in ("frozen_identical", "crash", "twelve_weeks_post_hoc", "v2_minus_c_per_week_pp",
                                          "order_sensitivity_pp", "fresh_window")}, indent=1))


if __name__ == "__main__":
    main()
