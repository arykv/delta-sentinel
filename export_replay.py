"""Write per-bar replays for the dashboard from the SAME engine as the study (study.simulate).

    .venv/bin/python export_replay.py
Outputs data/replays/<id>.json for the crash window (28 Nov-9 Dec) and every weekly study window.
"""
import json
import time
from pathlib import Path

from study import POLICIES, Market, simulate, ts, windows

HERE = Path(__file__).parent
OUT = HERE / "data" / "replays"; OUT.mkdir(exist_ok=True)
mk = Market(int(time.time())); hc = {}
wins = [("crash", ts("2026-11-28"), ts("2026-12-09"))] + [(time.strftime("%Y-%m-%d", time.gmtime(a)), a, b) for a, b in windows()]
index = []
for wid, t0, t1 in wins:
    res = {p: simulate(mk, t0, t1, POLICIES[p], health_cache=hc, detail=True) for p in ("A_unmanaged", "B_stops", "C_sentinel")}
    tl = []
    for k, row in enumerate(res["C_sentinel"]["timeline"]):
        sig = row["sig"] or {}
        tl.append({"t": row["t"], "S": round(row["S"], 1), "health": sig.get("health"), "p": sig.get("p"), "top": sig.get("top"),
                   "parts": sig.get("parts"), "locked": row["locked"],
                   **{p: {"equity": res[p]["timeline"][k]["equity"], "stress": res[p]["timeline"][k]["stress"], "bots": res[p]["timeline"][k]["bots"]}
                      for p in res}})
    logs = {p: sorted([{"t": d["t"], "text": f"{d['bot']}: " + {"stop": "trailing stop triggered (fills next bar)",
                                                                  "margin_call": "modeled margin call",
                                                                  "enter": f"entry decision {d.get('size', 0):.1f} BTC",
                                                                  "no_listing": "no listed expiry, skipped"}[d["action"]]}
                        for d in res[p]["decisions"] if not (d["action"] == "enter" and p != "C_sentinel" and False)]
                      + [{"t": iv["t"], "sentinel": True,
                           "text": (f"{iv['bot']}: entry " + ("held" if not iv["allowed"] else "cut to %.1f BTC" % iv["allowed"])
                                    + f" ({iv['text']})"
                                    if iv["kind"] == "entry" else iv["text"])} for iv in res[p]["interventions"]], key=lambda x: x["t"])
            for p in res}
    summ = {p: {"pnl": r["pnl"], "mdd": r["mdd"], "peak_stress": r["peak_stress"], "worst24h": r["worst24h"]} for p, r in res.items()}
    (OUT / f"{wid}.json").write_text(json.dumps({"id": wid, "t0": t0, "t1": t1, "timeline": tl, "logs": logs, "summary": summ}))
    index.append({"id": wid, "t0": t0, "t1": t1, "summary": summ})
    print(wid, {p: round(v["pnl"] * 100, 1) for p, v in summ.items()}, flush=True)
(OUT / "index.json").write_text(json.dumps(index))
