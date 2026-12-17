"""Build data/supervisor_presets.json: three historical books for the portfolio supervisor, rebuilt from the audited
continuous v3 run (research/audit/out/modes_E_v3_tqe.json) and Delta's recorded option mark candles.

Read-only on the study: it reads the run's trades and TQE log and the cached marks; it changes nothing.
Each preset's stress under v3's admission pair is checked against the stress the audit run logged for that hour.
"""
import json
import time
from pathlib import Path

import study

HERE = Path(__file__).resolve().parent
RUN = json.loads((HERE / "research/audit/out/modes_E_v3_tqe.json").read_text())["continuous"]


def utc(t):
    return time.strftime("%d %b %Y %H:%M UTC", time.gmtime(t))


def legs_of(tr, M, t, qty):
    out = []
    for k, sym in (("C", tr["call"]), ("P", tr["put"])):
        out.append({"id": sym, "bot": tr["bot"], "type": "option", "kind": k, "K": float(sym.split("-")[2]),
                    "settle": tr["settle"], "qty": qty, "mark": M.mark(sym).get(t), "bid": None, "ask": None, "sym": sym})
    return out


def book_at(M, t):
    pos = []
    for tr in RUN["trades"]:
        if tr["t_fill"] <= t < tr["exit_t"]:
            pos += legs_of(tr, M, t, -tr["size"])
    return pos


def logged_stress(t):
    p = RUN["path"]
    return p["stress"][p["t"].index(t)] if t in p["t"] else None


def main():
    M = study.Market(1796400000)
    out = []
    # 1) the hour v3 admitted trade 6 (Straddle 3d) on top of the Strangle 7d it already held
    tr6 = next(t for t in RUN["trades"] if t["id"] == 6)
    t = tr6["t_decide"]
    tq = next(x for x in RUN["tqe_log"] if x["t"] == t and x["bot"] == tr6["bot"])
    pos = book_at(M, t)
    out.append({"id": "admit_27oct", "title": f"{utc(t)}: the straddle bot asks to sell while the strangle is open",
                "kind": "historical replay", "t0": t, "S0": M.und[t], "positions": pos,
                "order": {"bot": tr6["bot"], "qty": 1.0, "legs": [dict(L, side="sell") for L in legs_of(tr6, M, t, -1.0)]},
                "v3_did": f"v3 admitted {tr6['size']} BTC (stress gate in 0.1 BTC steps). It settled at {utc(tr6['exit_t'])}, P&L ${tr6['pnl']:,.2f}.",
                "tqe": tq, "health": tr6["context"]["health"], "logged_stress": logged_stress(t),
                "source": "audited continuous v3 run + Delta MARK candles for each option (recorded history)"})
    # 2) the worst hour of the whole run: stress far over budget after entry
    p = RUN["path"]
    i = max(range(len(p["t"])), key=lambda j: p["stress"][j])
    t = p["t"][i]
    out.append({"id": "worst_30oct", "title": f"{utc(t)}: the same two bots, {(t - out[0]['t0']) // 3600} hours later: v3's worst hour",
                "kind": "historical replay", "t0": t, "S0": M.und[t], "positions": book_at(M, t), "order": None,
                "v3_did": "v3 checked stress only at entry, so nothing acted here. Both legs settled 2 hours later.",
                "logged_stress": logged_stress(t),
                "source": "audited continuous v3 run + Delta MARK candles for each option (recorded history)"})
    # 3) crash week: both bots open on 1 Dec
    t = 1796137200
    out.append({"id": "crash_1dec", "title": f"{utc(t)}: crash week, both bots open",
                "kind": "historical replay", "t0": t, "S0": M.und[t], "positions": book_at(M, t), "order": None,
                "v3_did": "Both positions were later closed by their stops on 3 Dec: P&L -$1,122.39 and -$2,370.67.",
                "logged_stress": logged_stress(t),
                "source": "audited continuous v3 run + Delta MARK candles for each option (recorded history)"})
    for pr in out:
        legs = [dict(L, last=L["mark"]) for L in pr["positions"]]
        pr["check_stress_study"] = round(max(0.0, -min(study.scen_pnl(legs, pr["S0"], pr["t0"]))), 2) if legs else 0.0
    (HERE / "data/supervisor_presets.json").write_text(json.dumps(out, indent=1))
    for pr in out:
        print(pr["id"], pr["title"], "logged", pr["logged_stress"], "recomputed", pr["check_stress_study"], len(pr["positions"]))


if __name__ == "__main__":
    main()
