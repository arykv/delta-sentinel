"""Step 2: every policy under three accounting modes (+ cost sensitivity), with full trade ledgers.
    .venv/bin/python research/audit/run_modes.py      # writes research/audit/out/modes_<policy>.json
"""
import json
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common  # noqa: E402,F401

import study  # noqa: E402
from policies import POLICIES, EXTRA  # noqa: E402
from audit.engine import run, path_stats  # noqa: E402

OUT = Path(__file__).parent / "out"
ALL = dict(POLICIES, K_fixed_fractional=EXTRA["K_fixed_fractional"])
CONFIGS = [("weekly_mark", dict(mode="weekly_mark")),
           ("weekly_liquidate_1.5", dict(mode="weekly_liquidate", liq_cost=0.015)),
           ("weekly_liquidate_3.0", dict(mode="weekly_liquidate", liq_cost=0.03)),
           ("continuous", dict(mode="continuous")),
           ("continuous_cost_x2", dict(mode="continuous", cost=0.03))]


def slim(r):
    tl = r["timeline"]
    return {"t": [x["t"] for x in tl], "equity": [round(x["equity"], 2) for x in tl],
            "stress": [None if x["stress"] is None else round(x["stress"], 1) for x in tl],
            "size_held": [x["size_held"] for x in tl], "in_market": [x["in_market"] for x in tl],
            "locked": [x["locked"] for x in tl]}


def one(name):
    mk = study.Market(common.DATA_END); hc = {}
    pol = ALL[name]; res = {}
    for label, kw in CONFIGS:
        r = run(mk, pol, study.windows(), mh_cache=hc, stress_every=1 if label == "continuous" else 0, **kw)
        item = {"trades": r["trades"], "decisions": r["decisions"], "interventions": r["interventions"],
                "tqe_log": r["tqe_log"]}
        if kw["mode"] == "continuous":
            item["final"] = r["final"]; item["stale"] = r["stale"]; item["path"] = slim(r)
            st = path_stats([x["equity"] for x in r["timeline"]]); st.pop("daily")
            item["stats"] = st
        else:
            item["weeks"] = r["weeks"]
        res[label] = item
    (OUT / f"modes_{name}.json").write_text(json.dumps(res))
    return name, {k: (v.get("final"), sum(w["final"] - 40000 for w in v["weeks"]) if "weeks" in v else None,
                      len(v["trades"])) for k, v in res.items()}


if __name__ == "__main__":
    with Pool(10) as p:
        for n, s in p.imap_unordered(one, list(ALL)):
            print(n, json.dumps(s), flush=True)
