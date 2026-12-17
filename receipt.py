"""Order receipts from the study engine: why Sentinel allowed one size and not the next step up.

    .venv/bin/python receipt.py            # writes data/receipts.json (crash + 12 weeks) and prints the crash receipts

Re-runs study.simulate() on the crash window (28 Nov - 9 Dec) under the frozen C_sentinel policy and frozen data
(Market end fixed to a cached snapshot, so no network fetch). For every gate decision it rebuilds the book three ways
from the scenario vectors the engine itself used: current book (open legs + entries reserved earlier in the same hour),
the requested 1.0 BTC, the approved size and the next 0.1 BTC step up. Nothing here changes a decision or the study.
"""
import json
from pathlib import Path

from study import POLICIES, Market, simulate, ts

HERE = Path(__file__).parent
FROZEN_END = 1797240573          # end of an existing cached BTC candle query (14 Dec 2026 09:29 UTC)
STEP = 0.1


def loss(base, unit, s):
    """Worst modeled loss of base + s * unit across scenarios, floored at 0, plus the binding scenario index."""
    pnl = [b + s * u for b, u in zip(base, unit)]
    k = min(range(len(pnl)), key=lambda i: pnl[i])
    return max(0.0, -pnl[k]), k, pnl


def build(iv):
    sc = iv["scen"]
    names = [f"BTC {dS:+.0%}, IV {dv * 100:+.0f} pts" for dS, dv in sc["scenarios"]]
    budget = iv["budget"]
    cur = loss(sc["base"], sc["unit"], 0.0)
    full = loss(sc["base"], sc["unit"], 1.0)
    out = {"t": iv["t"], "bot": iv["bot"], "requested": iv["requested"], "allowed": iv["allowed"], "budget": budget,
           "health": iv["health"], "reserved_legs": sc["reserved_legs"], "scenarios": names,
           "current": {"loss": cur[0], "pnl_by_scenario": cur[2]},
           "full": {"size": 1.0, "loss": full[0], "binding": names[full[1]], "pnl_by_scenario": full[2],
                    "excess": full[0] - budget},
           "unit_pnl_by_scenario": sc["unit"]}
    a = iv["allowed"]
    if a > 0:
        ok = loss(sc["base"], sc["unit"], a)
        out["approved"] = {"size": a, "loss": ok[0], "binding": names[ok[1]], "pnl_by_scenario": ok[2], "fits": ok[0] <= budget}
    if a < 1.0:
        nx = round(a + STEP, 10)
        bad = loss(sc["base"], sc["unit"], nx)
        out["next_step"] = {"size": nx, "loss": bad[0], "binding": names[bad[1]], "pnl_by_scenario": bad[2],
                            "fits": bad[0] <= budget, "excess": bad[0] - budget}
    out["reproduces_engine"] = abs(full[0] - iv["projected_stress"]) < 1e-6
    return out


def main():
    import time
    from study import windows
    mk = Market(FROZEN_END)
    wins = [("crash", ts("2026-11-28"), ts("2026-12-09"))] + [(time.strftime("%Y-%m-%d", time.gmtime(a)), a, b) for a, b in windows()]
    out = {}
    for wid, t0, t1 in wins:
        r = simulate(mk, t0, t1, POLICIES["C_sentinel"])
        out[wid] = {"pnl": r["pnl"], "receipts": [build(iv) for iv in r["interventions"] if iv["kind"] == "entry" and iv.get("scen")]}
        print(f"{wid}: C_sentinel P&L {r['pnl']:+.2%}, {len(out[wid]['receipts'])} stress-gate receipts, "
              f"all reproduce engine: {all(x['reproduces_engine'] for x in out[wid]['receipts'])}", flush=True)
    (HERE / "data" / "receipts.json").write_text(json.dumps(out, indent=1, default=lambda o: o.item()))
    for x in out["crash"]["receipts"]:
        print(f"\n{x['t']} {x['bot']}: requested {x['requested']} BTC, allowed {x['allowed']} BTC, health {x['health']}")
        print(f"  current book loss ${x['current']['loss']:,.2f} | full size ${x['full']['loss']:,.2f} "
              f"({x['full']['binding']}, ${x['full']['excess']:,.2f} over ${x['budget']:,.0f}) | engine match {x['reproduces_engine']}")
        if "approved" in x:
            print(f"  approved {x['approved']['size']} BTC -> ${x['approved']['loss']:,.2f} fits={x['approved']['fits']}")
        if "next_step" in x:
            n = x["next_step"]
            print(f"  next step {n['size']} BTC -> ${n['loss']:,.2f} ({n['binding']}) fits={n['fits']} excess ${n['excess']:,.2f}")


if __name__ == "__main__":
    main()
