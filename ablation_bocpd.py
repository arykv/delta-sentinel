"""Did Bayesian change-point detection (BOCPD) change a decision? Diagnostic, exploratory, not tuned.

    .venv/bin/python ablation_bocpd.py      # writes data/ablation_bocpd.json

Frozen model: C_sentinel (health = max of vol_ratio, shock, changepoint percentiles). Diagnostic variant: the same
policy with the changepoint detector removed. The variant gets its own calibration distribution from the same prior
data (fit 90-30 days, calibration 30 days before each window), so both target the same 5% / 1% alert budgets.
Same stress gate, cost, fill timing and lock semantics. No dates or thresholds were searched.

Three separate questions per week: did the score change, did the first lock time change, did any entry decision
change. Then the 19 Nov 09:00 UTC lock is traced bar by bar.
"""
import json
import time
from pathlib import Path

import numpy as np

from health import MarketHealth
from receipt import FROZEN_END
from study import DAY, POLICIES, Market, simulate, windows

HERE = Path(__file__).parent
NO_CP = dict(POLICIES["C_sentinel"], health=("vol_ratio", "shock"))
D = lambda t: time.strftime("%d %b %H:%M", time.gmtime(t))


def health_models(mk, t0, t1):
    und = mk.und
    all_t = sorted(t for t in und if t <= t1 + 2 * DAY); idx = {t: i for i, t in enumerate(all_t)}
    i0 = idx[min(t for t in all_t if t >= t0)]
    closes = np.array([und[t] for t in all_t])
    fit, calib = slice(i0 - 90 * 24, i0 - 30 * 24), slice(i0 - 30 * 24, i0)
    full = MarketHealth(closes, fit, calib)
    nocp = type("MH", (MarketHealth,), {"FEATS": ("vol_ratio", "shock")})(closes, fit, calib)
    return full, nocp, idx


def main():
    mk = Market(FROZEN_END); hc = {}
    weeks, trace = [], None
    for t0, t1 in windows():
        a = simulate(mk, t0, t1, POLICIES["C_sentinel"], health_cache=hc)
        b = simulate(mk, t0, t1, NO_CP, health_cache=hc)
        ha = [r["health"] for r in a["timeline"]]; hb = [r["health"] for r in b["timeline"]]
        lock_a = next((iv["t"] for iv in a["interventions"] if iv["kind"] == "lock"), None)
        lock_b = next((iv["t"] for iv in b["interventions"] if iv["kind"] == "lock"), None)
        ent = lambda r: {(d["t"], d["bot"]): d["size"] for d in r["decisions"] if d["action"] == "enter"}
        ea, eb = ent(a), ent(b)
        changed = [{"t": k[0], "bot": k[1], "with_bocpd": ea.get(k), "without": eb.get(k)}
                   for k in sorted(set(ea) | set(eb)) if ea.get(k) != eb.get(k)]
        w = {"t0": t0, "week": time.strftime("%d %b", time.gmtime(t0)),
             "pnl_with": a["pnl"], "pnl_without": b["pnl"], "diff_pp": (a["pnl"] - b["pnl"]) * 100,
             "hours_below70": [sum(h < 70 for h in ha), sum(h < 70 for h in hb)],
             "hours_below40": [sum(h < 40 for h in ha), sum(h < 40 for h in hb)],
             "bars_score_differs": sum(abs(x - y) > 0.05 for x, y in zip(ha, hb)),
             "first_lock": [lock_a, lock_b], "locked_hours": [a["locked_hours"], b["locked_hours"]],
             "entry_changes": changed,
             "deployed_btc": [sum(ea.values()), sum(eb.values())]}
        weeks.append(w)
        print(f"{w['week']}: P&L {a['pnl']:+.2%} vs {b['pnl']:+.2%} | lock {D(lock_a) if lock_a else '-'} vs "
              f"{D(lock_b) if lock_b else '-'} | entries changed {len(changed)} | <40 h {w['hours_below40']}", flush=True)
        for iv in a["interventions"]:
            if iv["kind"] == "lock" and time.strftime("%d %b %H", time.gmtime(iv["t"])) == "19 Nov 09":
                full, nocp, idx = health_models(mk, t0, t1)
                i = idx[iv["t"]]
                bars = []
                for k in range(i - 4, i + 2):
                    t = sorted(idx, key=idx.get)[k]
                    sa, sb = full.at(k), nocp.at(k)
                    bars.append({"t": t, "btc": float(mk.und[t]), "ret_pct": float(full.f["r"][k] * 100),
                                 "p_run_le_3h": float(full.f["changepoint"][k]), "ranks": sa["parts"],
                                 "health": sa["health"], "top": sa["top"], "health_without_bocpd": sb["health"]})
                trace = {"lock_t": iv["t"], "lock_health": iv["health"], "driver": iv["driver"], "bars": bars,
                         "lock_without_bocpd": lock_b, "pnl_with": a["pnl"], "pnl_without": b["pnl"],
                         "entry_changes": changed}
    d = [w["diff_pp"] for w in weeks]
    summary = {"mean_diff_pp": float(np.mean(d)), "weeks_with_better": sum(x > 1e-9 for x in d),
               "weeks_with_worse": sum(x < -1e-9 for x in d), "weeks_identical": sum(abs(x) <= 1e-9 for x in d),
               "weeks_first_lock_changed": sum(w["first_lock"][0] != w["first_lock"][1] for w in weeks),
               "weeks_any_entry_changed": sum(bool(w["entry_changes"]) for w in weeks),
               "note": "exploratory paired comparison on the frozen 12 weeks; not a pre-registered test"}
    (HERE / "data" / "ablation_bocpd.json").write_text(json.dumps({"summary": summary, "weeks": weeks, "trace_19nov": trace},
                                                                 indent=1, default=lambda o: o.item()))
    print(json.dumps(summary, indent=1))
    if trace:
        print("\n19 Nov lock trace (UTC bar close):")
        for x in trace["bars"]:
            print(f"  {D(x['t'])} BTC {x['btc']:,.0f} ret {x['ret_pct']:+.2f}% P(run<=3h) {x['p_run_le_3h']:.3f} "
                  f"ranks {x['ranks']} health {x['health']} (top {x['top']}) | without BOCPD {x['health_without_bocpd']}")
        print(f"  lock without BOCPD: {D(trace['lock_without_bocpd']) if trace['lock_without_bocpd'] else 'none'}")


if __name__ == "__main__":
    main()
