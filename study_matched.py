"""Size-matched control: is Sentinel's edge just trading smaller?

B_matched = per-bot trailing stops, every entry at the SAME average size that Sentinel actually deployed across all
windows (one global number per bot, so nothing is fitted to an individual window).
    .venv/bin/python study_matched.py   (after study.py)
"""
import json
import time
from pathlib import Path

import numpy as np

from study import POLICIES, Market, simulate, windows

HERE = Path(__file__).parent
S = json.loads((HERE / "data" / "study.json").read_text())
sizes = {}
for w in S["windows"]:
    for dcs in w["policies"]["C_sentinel"]["decisions"]:
        if dcs["action"] == "enter":
            sizes.setdefault(dcs["bot"], []).append(dcs["size"])
avg = {k: float(np.mean(v)) for k, v in sizes.items()}
overall = float(np.mean([x for v in sizes.values() for x in v]))
print("Sentinel average deployed size per entry decision:", avg, "overall", round(overall, 3))
mk = Market(int(time.time()))
rows = []
for (t0, t1), w in zip(windows(), S["windows"]):
    r = simulate(mk, t0, t1, dict(POLICIES["B_stops"], size=round(overall, 2)))
    rows.append({"t0": t0, "pnl": r["pnl"], "mdd": r["mdd"], "worst24h": r["worst24h"], "daily": r["daily"]})
    print(time.strftime("%d %b", time.gmtime(t0)), f"B_matched {r['pnl']:+.2%}  C {w['policies']['C_sentinel']['pnl']:+.2%}  B {w['policies']['B_stops']['pnl']:+.2%}", flush=True)
(HERE / "data" / "study_matched.json").write_text(json.dumps({"size": overall, "per_bot_avg": avg, "windows": rows}))
