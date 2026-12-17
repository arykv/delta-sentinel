"""Step 1 of the audit: the engine's weekly_mark mode must reproduce study.simulate window by window, for every
policy, before its other modes are trusted. Also checks the trade ledger adds up (sum of trade P&L = equity change).
    .venv/bin/python research/audit/validate.py        # writes research/audit/out/validate.json
"""
import json
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common  # noqa: E402,F401  (redirects new API responses away from data/raw)

import study  # noqa: E402
from policies import POLICIES  # noqa: E402
from audit.engine import run  # noqa: E402

OUT = Path(__file__).parent / "out"


def one(name):
    mk = study.Market(common.DATA_END); hc = {}
    pol = POLICIES[name]
    eng = run(mk, pol, study.windows(), "weekly_mark", stress_every=0)
    rows = []
    for w, (t0, t1) in zip(eng["weeks"], study.windows()):
        ref = study.simulate(mk, t0, t1, pol, health_cache=hc)
        led = sum(tr["pnl"] for tr in eng["trades"] if tr["week"] == eng["weeks"].index(w))
        rows.append({"t0": t0, "study_final": ref["final"], "engine_final": round(w["final"], 2),
                     "diff": round(w["final"] - ref["final"], 4), "ledger_sum": round(led, 2),
                     "ledger_gap": round(led - (w["final"] - 40000), 4)})
    return name, rows


if __name__ == "__main__":
    with Pool(9) as p:
        res = dict(p.map(one, list(POLICIES)))
    ok = True
    for n, rows in res.items():
        md = max(abs(r["diff"]) for r in rows); lg = max(abs(r["ledger_gap"]) for r in rows)
        ok &= md < 0.011 and lg < 0.02
        print(f"{n:16s} max |engine - study| ${md:.4f}   max |ledger - equity change| ${lg:.4f}")
    (OUT / "validate.json").write_text(json.dumps({"all_match": ok, "policies": res}, indent=1))
    print("ALL MATCH" if ok else "MISMATCH")
