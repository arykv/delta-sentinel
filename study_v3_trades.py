"""Trade ledger to settlement (evaluation only). The 12-week study marks open positions at each week's end and drops
them, for every policy. Here every entry each policy admitted in those weeks is run alone to settlement (or its stop)
at the admitted size with that policy's stop rule, so no result depends on where a week happened to end. Positions
opened near a week's end can overlap the next week's trades; the study's bots could not hold both.
    .venv/bin/python study_v3_trades.py     # writes data/study_v3_trades.json
"""
import json
import time
from pathlib import Path

import study
import study_v3
from replay2 import BOTS
from study_v3_table import standalone

HERE = Path(__file__).parent


def main():
    mk = study.Market(int(time.time())); hc = {}
    T = json.loads((HERE / "data" / "study_v3_table.json").read_text())
    spec = {b["name"]: b for b in BOTS}
    out = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "doc": __doc__, "policies": {}}
    pols = dict(study_v3.POL)
    pols["T_drawdown"] = study.POLICIES["T_drawdown"]
    pols["G_drawdown_only"] = dict(stops=False, ddthr=0.05)
    pols["F_vol_target"] = dict(stops=True, stop_scaled=True, voltarget=T["vol_target_reference"])
    pols["H_matched_v3"] = dict(stops=True, stop_scaled=True, size=T["policies"]["H_matched_v3"]["definition"]["size"])
    for n in T["policies"]:
        pol = pols[n]
        stop = None if not pol.get("stops") else ("scaled" if pol.get("stop_scaled") else "plain")
        trades, week_sum = [], 0.0
        for t0, t1 in study.windows():
            r = study.simulate(mk, t0, t1, pol, health_cache=hc)
            week_sum += r["final"] - 40_000
            for d in r["decisions"]:
                if d["action"] == "enter" and d["size"] > 0:
                    v = standalone(mk, d["t"], spec[d["bot"]], d["size"], stop=stop)
                    if v is not None:
                        trades.append({"t": d["t"], "bot": d["bot"], "size": d["size"], "pnl_usd": v})
        pn = [tr["pnl_usd"] for tr in trades]
        out["policies"][n] = {"stop_rule": stop, "trades": len(pn), "won": sum(v > 0 for v in pn),
                              "to_settlement_usd": round(sum(pn), 2), "to_settlement_pct_of_40k": round(sum(pn) / 400, 2),
                              "weekly_marked_usd": round(week_sum, 2), "worst_trade_usd": round(min(pn), 2) if pn else 0.0,
                              "best_trade_usd": round(max(pn), 2) if pn else 0.0, "list": trades}
        print(n, {k: v for k, v in out["policies"][n].items() if k != "list"}, flush=True)
    (HERE / "data" / "study_v3_trades.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
