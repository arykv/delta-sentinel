"""Adversarial abstention test, continuous accounting over the 12 study weeks (decisions 17 Sep-9 Dec 2026, every
position run to settlement). Defined 16 Dec 2026 ~04:00 IST, after the continuous v3 result was known (so this is a
post-hoc control on the study period; the confirmatory version runs on the untouched pre-Sep data, see PREREG).
Placebos sit on top of v2 (C) and replace v3's quality check with a random skip:
  P1 matched count    one skip probability = v3's continuous skip rate (TQE skips / TQE assessments)
  P2 matched per bot  each bot skipped at v3's own per-bot skip rate (closer match of exposure, since the 7-day
                      strangle holds risk ~2x longer than the 3-day straddle)
  P3 matched regime   skip rate matched to v3's within each trailing-7-day realised-vol tercile (terciles from
                      pre-study data, 8 Apr-16 Sep 2026), so random picks face the same regimes v3 traded in
Simple deterministic filters on top of v2 (the "is the AI needed?" ablation; no parameter fitted on outcomes):
  R1 low-vol only     trade only when trailing 7-day realised vol is in the lowest pre-study tercile
  R2 IV rich          trade only when the entry's implied vol exceeds trailing 7-day realised vol (a naive premium test)
  R3 IV rich x1.2     ... exceeds it by 20%
    .venv/bin/python research/audit/abstention.py [seeds]
"""
import json
import math
import random
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common  # noqa: E402

import numpy as np  # noqa: E402
import study  # noqa: E402
from policies import POLICIES  # noqa: E402
from replay2 import BOTS, implied_vol  # noqa: E402
from audit.engine import run, path_stats, _choose  # noqa: E402

OUT = Path(__file__).parent / "out"
SPEC = {b["name"]: b for b in BOTS}
MK = None


def mk():
    global MK
    if MK is None:
        MK = study.Market(common.DATA_END)
    return MK


def rv7(t):
    m = mk(); ts = sorted(x for x in m.und if t - 168 * 3600 <= x <= t)
    c = np.array([m.und[x] for x in ts]); r = np.diff(np.log(c))
    return math.sqrt(float((r ** 2).mean()) * 8760)


def terciles():
    m = mk(); a, b = common.ROOT, None
    ts = sorted(x for x in m.und if study.ts("2026-04-08") <= x < study.ts("2026-09-17"))
    vals = [rv7(t) for t in ts[168::24]]
    return [float(np.quantile(vals, 1 / 3)), float(np.quantile(vals, 2 / 3))]


def bucket(t, th):
    v = rv7(t); return 0 if v < th[0] else 1 if v < th[1] else 2


def entry_iv(t, bot):
    m = mk(); S = m.und[t]; o = _choose(m, SPEC[bot], t, S)
    T = (o["settle"] - t) / (365 * 86400)
    return float(np.mean([implied_vol(m.mark(o[k][1])[t], S, o[k][0], T, k) for k in "CP"]))


def summarise(r):
    eq = [x["equity"] for x in r["timeline"]]
    st = path_stats(eq); st.pop("daily")
    tl = r["timeline"]
    return {"pnl": round(r["final"] - 40000, 2), "trades": len(r["trades"]),
            "in_market": round(float(np.mean([x["in_market"] for x in tl])), 4),
            "btc_hours": round(float(sum(x["size_held"] for x in tl)), 1), **{k: round(v, 4) if isinstance(v, float) else v for k, v in st.items()}}


def job(args):
    kind, seed, rates = args
    pol = POLICIES["C_v2"]
    if kind == "P1":
        fn = lambda t, b, c: random.Random(f"P1-{seed}-{t}-{b}").random() < rates
    elif kind == "P2":
        fn = lambda t, b, c: random.Random(f"P2-{seed}-{t}-{b}").random() < rates[b]
    elif kind == "P3":
        th = rates["th"]
        fn = lambda t, b, c: random.Random(f"P3-{seed}-{t}-{b}").random() < rates["p"][bucket(t, th)]
    elif kind == "R1":
        th = rates; fn = lambda t, b, c: bucket(t, th) != 0
    elif kind == "R2":
        fn = lambda t, b, c: entry_iv(t, b) <= rv7(t)
    elif kind == "R3":
        fn = lambda t, b, c: entry_iv(t, b) <= 1.2 * rv7(t)
    r = run(mk(), pol, study.windows(), "continuous", rand_fn=fn, stress_every=0)
    return kind, seed, summarise(r)


if __name__ == "__main__":
    seeds = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    E = json.loads((OUT / "modes_E_v3_tqe.json").read_text())["continuous"]
    log = E["tqe_log"]
    p_all = sum(q["decision"] == "SKIP" for q in log) / len(log)
    p_bot = {b: sum(q["decision"] == "SKIP" for q in log if q["bot"] == b) / max(1, sum(q["bot"] == b for q in log)) for b in SPEC}
    th = terciles()
    nb = [0, 0, 0]; sb = [0, 0, 0]
    for q in log:
        k = bucket(q["t"], th); nb[k] += 1; sb[k] += q["decision"] == "SKIP"
    p_reg = [sb[k] / nb[k] if nb[k] else p_all for k in range(3)]
    meta = {"tqe_assessments": len(log), "skip_rate": p_all, "skip_rate_by_bot": p_bot, "rv7_terciles": th,
            "assessments_by_tercile": nb, "skip_rate_by_tercile": p_reg}
    print(json.dumps(meta), flush=True)
    jobs = [("R1", 0, th), ("R2", 0, None), ("R3", 0, None)]
    jobs += [("P1", s, p_all) for s in range(seeds)] + [("P2", s, p_bot) for s in range(seeds)]
    jobs += [("P3", s, {"th": th, "p": p_reg}) for s in range(seeds)]
    res = {"meta": meta, "runs": []}
    with Pool(14) as p:
        for i, (k, s, sm) in enumerate(p.imap_unordered(job, jobs, chunksize=4)):
            res["runs"].append({"kind": k, "seed": s, **sm})
            if k.startswith("R") or i % 50 == 0:
                print(k, s, sm["pnl"], sm["trades"], flush=True)
    (OUT / "abstention.json").write_text(json.dumps(res))
    print("done")
