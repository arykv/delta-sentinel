"""Post-hoc controls for the frozen v3 result (no v3 parameter changes; run after study_v3.py).
  1. Random-skip placebo: Sentinel v2 skipping entries at random with v3's measured skip rate (43/54), 300 seeds.
     If v3 only wins by trading less, its 12-week mean should sit inside this distribution.
  2. Cost and delay sensitivity for v2 and v3: 2x and 3x costs, 2-hour fill delay (the engine still assumes 1.5%).
    .venv/bin/python study_v3_controls.py     # writes data/study_v3_controls.json
"""
import json, time
from pathlib import Path
import numpy as np
import study, study_v3

HERE = Path(__file__).parent


def main():
    mk = study.Market(int(time.time())); hc = {}
    v3 = json.loads((HERE / "data" / "study_v3.json").read_text())
    rate = v3["tqe_decisions"]["skip_price"] / v3["tqe_decisions"]["assessed"]
    W = study.windows()
    e_mean = v3["twelve_weeks_retrospective"]["E_v3_tqe"]["mean_week_pct"]
    means, worst = [], []
    for seed in range(300):
        pol = dict(study_v3.POL["C_v2"], rand_skip=(seed, rate))
        p = [study.simulate(mk, t0, t1, pol, health_cache=hc)["pnl"] * 100 for t0, t1 in W]
        means.append(float(np.mean(p))); worst.append(float(np.min(p)))
        if seed % 50 == 0:
            print(seed, round(means[-1], 2), flush=True)
    m = np.array(means)
    out = {"skip_rate": round(rate, 3), "seeds": len(m), "v3_mean_week_pct": e_mean,
           "placebo_mean_week_pct": {"mean": round(float(m.mean()), 2), "p5": round(float(np.percentile(m, 5)), 2),
                                     "p95": round(float(np.percentile(m, 95)), 2), "max": round(float(m.max()), 2)},
           "share_of_placebos_at_or_above_v3": round(float((m >= e_mean).mean()), 4),
           "placebo_worst_week_pct": {"median": round(float(np.median(worst)), 2), "best": round(float(max(worst)), 2)}}
    sens = {}
    for label, kw in {"cost_x2": dict(cost=0.03), "cost_x3": dict(cost=0.045), "fill_delay_2h": dict(delay=2)}.items():
        sens[label] = {}
        for n in ("C_v2", "E_v3_tqe"):
            p = np.array([study.simulate(mk, t0, t1, study_v3.POL[n], health_cache=hc, **kw)["pnl"] for t0, t1 in W]) * 100
            sens[label][n] = {"mean_week_pct": round(float(p.mean()), 2), "worst_week_pct": round(float(p.min()), 2),
                              "sum_of_weeks_pct": round(float(p.sum()), 2)}
        print(label, sens[label], flush=True)
    out["sensitivity"] = sens
    (HERE / "data" / "study_v3_controls.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
