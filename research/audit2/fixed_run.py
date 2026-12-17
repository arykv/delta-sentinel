"""One continuous-account run of a fixed-size policy with H_matched_v3's exact rules (stops=True, stop_scaled=True,
size=s), through the audited engine research/audit/engine.py, same weeks, cost 1.5%, delay 1 h, stress every hour.
Results are cached in research/audit2/out/fixed/size_<s>.json (s in BTC per bot, 0.001 BTC grid).
    .venv/bin/python research/audit2/fixed_run.py 0.05      # validation: must reproduce modes_H_matched_v3.json
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

import study  # noqa: E402
from audit.engine import run  # noqa: E402

FIXED = lib.OUT / "fixed"
FIXED.mkdir(exist_ok=True)
_MK = None


def market():
    global _MK
    if _MK is None:
        _MK = study.Market(lib.common.DATA_END)
    return _MK


def run_size(s):
    s = round(float(s), 3)
    f = FIXED / f"size_{s:.3f}.json"
    if f.exists():
        return json.loads(f.read_text())
    mk = market()
    t0 = time.time()
    pol = dict(stops=True, stop_scaled=True, size=s)
    r = run(mk, pol, study.windows(), mode="continuous", stress_every=1)
    tl = r["timeline"]
    res = {"size": s, "policy": pol, "seconds": round(time.time() - t0, 1), "final": r["final"],
           "trades": r["trades"],
           "path": {"t": [x["t"] for x in tl], "S": [x["S"] for x in tl], "equity": [x["equity"] for x in tl],
                    "stress": [x["stress"] for x in tl], "size_held": [x["size_held"] for x in tl],
                    "in_market": [x["in_market"] for x in tl]}}
    f.write_text(json.dumps(res))
    return res


if __name__ == "__main__":
    res = run_size(float(sys.argv[1]))
    print(res["size"], res["seconds"], "s", round(res["final"], 2), len(res["trades"]), len(res["path"]["t"]))
