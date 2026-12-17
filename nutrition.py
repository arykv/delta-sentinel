"""Strategy "nutrition label" for each bot, built only from evidence already in this folder (no new runs, no tuning).

    .venv/bin/python nutrition.py      # writes data/nutrition.json

Sources: data/study_v3_trades.json (every entry of the 12 study weeks run alone to settlement at 1 BTC),
data/study_v3_table.json (v3's decisions), data/study_v3.json (forecast check), data/exec_cost_summary.json
(measured Delta India entry cost). Retrospective and simulated: a description of what these bots did, not a forecast.
"""
import json
import time
from pathlib import Path

import numpy as np

from replay2 import BOTS

HERE = Path(__file__).parent
WHAT = {"Straddle 3d": "Sells 1 BTC of an at-the-money call and put, about 3 days to expiry, at 12:00 UTC whenever it is flat.",
        "Strangle 7d": "Sells 1 BTC of a call and a put about 5% out of the money, about 7 days to expiry, at 12:00 UTC whenever it is flat."}
D = HERE / "data"


def stats(pnl):
    x = np.array(pnl, dtype=float)
    if not len(x):
        return None
    w, l = x[x > 0], x[x <= 0]
    k = max(1, int(len(x) * 0.1))
    worst3 = np.sort(x)[:3]
    return {"trades": int(len(x)), "win_rate": round(float((x > 0).mean()), 3), "mean_usd": round(float(x.mean()), 2),
            "median_usd": round(float(np.median(x)), 2), "avg_win_usd": round(float(w.mean()), 2) if len(w) else None,
            "avg_loss_usd": round(float(l.mean()), 2) if len(l) else None, "best_usd": round(float(x.max()), 2),
            "worst_usd": round(float(x.min()), 2), "worst_10pct_mean_usd": round(float(np.sort(x)[:k].mean()), 2),
            "total_usd": round(float(x.sum()), 2),
            "worst3_vs_all_gains": round(float(-worst3.sum() / w.sum()), 2) if len(w) and w.sum() > 0 else None}


def main():
    tr = json.loads((D / "study_v3_trades.json").read_text())["policies"]
    tb = json.loads((D / "study_v3_table.json").read_text())
    v3 = json.loads((D / "study_v3.json").read_text())
    ex = json.loads((D / "exec_cost_summary.json").read_text()) if (D / "exec_cost_summary.json").exists() else {}
    fc = v3["forecast_check"]
    out = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "doc": __doc__,
           "period": "17 Sep – 10 Dec 2026 (12 weeks), Delta hourly marks, fills 1 h later at mark ∓ 1.5%",
           "market": {"share_iv_below_realised": round(1 - fc["share_iv_above_realised"], 3), "n": fc["n"],
                      "mean_implied_vol": fc["mean_implied_vol"], "mean_realised_vol": fc["mean_realised_vol"]},
           "bots": {}}
    for b in BOTS:
        n = b["name"]
        raw = [t["pnl_usd"] for t in tr["A_unmanaged"]["list"] if t["bot"] == n]
        stp = [t["pnl_usd"] for t in tr["B_stops"]["list"] if t["bot"] == n]
        dec = [q for q in tb["v3_decisions"] if q["bot"] == n and q["realised_pnl_1btc"] is not None]
        ap = [q["realised_pnl_1btc"] for q in dec if q["decision"] == "APPROVE"]
        sk = [q["realised_pnl_1btc"] for q in dec if q["decision"] == "SKIP"]
        e = ex.get("bots", {}).get(n, {}).get("entry_sell_all_in_pct", {})
        out["bots"][n] = {
            "what_it_does": WHAT[n],
            "as_run_1btc_no_stops": stats(raw),
            "with_10pct_trailing_stop": stats(stp),
            "v3": {"assessed": len(dec), "approved": len(ap),
                   "approved_mean_usd": round(float(np.mean(ap)), 2) if ap else None,
                   "skipped_mean_usd": round(float(np.mean(sk)), 2) if sk else None},
            "entry_cost_measured": {"median_pct": e.get("median"), "n_snapshots": e.get("n"),
                                    "assumed_pct": ex.get("assumed_cost_pct")},
        }
        print(n, json.dumps(out["bots"][n]["as_run_1btc_no_stops"]))
    (D / "nutrition.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
