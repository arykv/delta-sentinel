"""Independent audit of the stress gate on the frozen study paths. Diagnostic only: nothing here changes the study.

    .venv/bin/python audit_gate.py          # writes data/audit_gate.json

1. Admission check. For every entry the C_sentinel policy approved, rebuild the book from positions: every open leg
   at the decision bar plus entries approved earlier in the same bar (reserved, not yet filled) plus this entry, all
   priced at the decision bar's marks. Recompute the worst scenario loss here, from positions, instead of reading the
   gate's own yes/no. The Black-Scholes pricer is shared with the engine; the exposure bookkeeping is not.
2. After admission. Hours on which the open book's modeled stress exceeded the budget, each excursion classified by
   what started it: a fill landing that hour, or market movement on positions already held.
3. Funnel. Every 12:00 entry slot per bot: not eligible (bot busy or stopped), no listed quote, held by lock, held by
   watch, rejected by stress, resized, full approval, then filled or fill skipped. Requested vs approved BTC.
4. Sequence. Same-bar requests are decided in a fixed bot order (straddle, then strangle). Re-run with the order
   reversed, as a labelled diagnostic, and report what changes.
5. Locked time on [start, end): a window has 169 hourly samples spanning 168 elapsed hours; count elapsed hours.
"""
import json
import time
from pathlib import Path

import study
from receipt import FROZEN_END
from replay2 import SCEN, bs, implied_vol
from study import BUDGET, DAY, HOUR, POLICIES, Market, simulate, ts, windows

HERE = Path(__file__).parent
D = lambda t: time.strftime("%d %b %H:%M", time.gmtime(t))


def book_loss(legs, S, t, mk, at):
    """Worst loss over the scenario grid of `legs` priced at marks of bar `at` (floored at zero)."""
    pnl = []
    for dS, dv in SCEN:
        c = 0.0
        for L in legs:
            m = mk.mark(L["sym"]).get(at, L["last"])
            T = (L["settle"] - t) / (365 * DAY)
            v = implied_vol(m, S, L["K"], T, L["kind"])
            c += L["qty"] * (bs(S * (1 + dS), L["K"], T, v + dv, L["kind"]) - bs(S, L["K"], T, v, L["kind"]))
        pnl.append(c)
    return max(0.0, -min(pnl))


def audit_window(mk, wid, t0, t1):
    r = simulate(mk, t0, t1, POLICIES["C_sentinel"], detail=True)
    rows = {row["t"]: row for row in r["timeline"]}
    ivs = {(iv["t"], iv["bot"]): iv for iv in r["interventions"] if iv["kind"] == "entry"}
    f = dict(slots=0, not_eligible=0, no_listing=0, held_lock=0, held_watch=0, rejected_stress=0, resized=0, full=0,
             filled=0, fill_skipped=0, requested_btc=0.0, approved_btc=0.0, filled_btc=0.0)
    admissions = []
    reserved = {}
    noon = [t for t in rows if time.gmtime(t).tm_hour == 12]
    by_t = {}
    for d in r["decisions"]:
        if d["action"] in ("enter", "no_listing"):
            by_t.setdefault(d["t"], []).append(d)
    for t in noon:
        f["slots"] += 2
        ds = by_t.get(t, [])
        f["not_eligible"] += 2 - len(ds)
        row, nxt = rows[t], rows.get(t + HOUR)
        held = [L for b in row["bots"] for L in b["legs"]]
        reserved_legs = []
        for d in ds:
            if d["action"] == "no_listing":
                f["no_listing"] += 1; continue
            f["requested_btc"] += 1.0
            iv = ivs.get((t, d["bot"]))
            why = iv["text"] if iv else ""
            if d["size"] == 0:
                f["held_lock" if why == "risk locked" else "held_watch" if why.startswith("health") else "rejected_stress"] += 1
                continue
            f["resized" if d["size"] < 1.0 else "full"] += 1
            f["approved_btc"] += d["size"]
            nb = next(b for b in nxt["bots"] if b["name"] == d["bot"]) if nxt else None
            new = [dict(L) for L in (nb["legs"] if nb else []) if L["sym"] not in {x["sym"] for x in held}]
            if not new:
                f["fill_skipped"] += 1
                admissions.append({"t": t, "bot": d["bot"], "size": d["size"], "fill": "skipped (no mark at fill bar)"})
                continue
            f["filled"] += 1; f["filled_btc"] += d["size"]
            loss = book_loss(held + reserved_legs + new, row["S"], t, mk, t)
            reserved_legs += new
            admissions.append({"t": t, "bot": d["bot"], "size": d["size"], "loss_at_admission": loss,
                               "within_budget": loss <= BUDGET + 0.01, "gate_projected_full": iv["projected_stress"] if iv else None})
    over, episodes, prev = [], [], False
    order = sorted(rows)
    for k, t in enumerate(order):
        st = rows[t]["stress"]
        is_over = st > BUDGET
        if is_over and not prev:
            before = {L["sym"] for b in rows[order[k - 1]]["bots"] for L in b["legs"]} if k else set()
            now = {L["sym"] for b in rows[t]["bots"] for L in b["legs"]}
            episodes.append({"start": t, "stress": st, "cause": "fill landed this hour" if now - before else "market movement on held positions"})
        if is_over:
            over.append(t); episodes[-1]["peak"] = max(episodes[-1].get("peak", 0), st); episodes[-1]["end"] = t
        prev = is_over
    locked_elapsed = sum(HOUR for a, b in zip(order, order[1:]) if rows[a]["locked"]) / HOUR
    return {"window": wid, "pnl": r["pnl"], "funnel": f, "admissions": admissions, "hours_over_budget": len(over),
            "excursions": episodes, "peak_stress": r["peak_stress"], "samples": len(order),
            "elapsed_hours": (order[-1] - order[0]) / HOUR, "locked_samples": r["locked_hours"],
            "locked_elapsed_hours": locked_elapsed}


def main():
    mk = Market(FROZEN_END)
    wins = [("crash", ts("2026-11-28"), ts("2026-12-09"))] + [(time.strftime("%Y-%m-%d", time.gmtime(a)), a, b) for a, b in windows()]
    res = []
    for wid, t0, t1 in wins:
        a = audit_window(mk, wid, t0, t1)
        res.append(a)
        bad = [x for x in a["admissions"] if x.get("within_budget") is False]
        print(f"{wid}: approvals {len([x for x in a['admissions'] if 'loss_at_admission' in x])}, over budget at admission {len(bad)}, "
              f"hours over budget {a['hours_over_budget']}, locked {a['locked_samples']} samples / {a['locked_elapsed_hours']:.0f} h", flush=True)
    weeks = [a for a in res if a["window"] != "crash"]
    tot = {k: sum(a["funnel"][k] for a in weeks) for k in weeks[0]["funnel"]}
    adm = [x for a in weeks for x in a["admissions"] if "loss_at_admission" in x]
    exc = [dict(e, window=a["window"]) for a in res for e in a["excursions"]]
    # sequence diagnostic: reverse the same-bar decision order
    base_bots = study.BOTS
    seq = []
    try:
        study.BOTS = base_bots[::-1]
        for wid, t0, t1 in wins:
            rv = simulate(mk, t0, t1, POLICIES["C_sentinel"])
            fw = next(a for a in res if a["window"] == wid)
            seq.append({"window": wid, "pnl_frozen_order": fw["pnl"], "pnl_reversed": rv["pnl"]})
    finally:
        study.BOTS = base_bots
    receipts = json.loads((HERE / "data" / "receipts.json").read_text())
    by_bot = {}
    for wid, v in receipts.items():
        if wid == "crash":
            continue
        for x in v["receipts"]:
            by_bot[x["bot"]] = by_bot.get(x["bot"], 0) + 1
    summary = {
        "weeks": len(weeks), "funnel_12_weeks": tot,
        "approvals_checked": len(adm), "approvals_over_budget_at_admission": sum(not x["within_budget"] for x in adm),
        "max_loss_at_admission": max((x["loss_at_admission"] for x in adm), default=None),
        "approvals_with_fill_skipped": tot["fill_skipped"],
        "excursions_over_budget": [{"window": e["window"], "start": D(e["start"]), "end": D(e["end"]), "peak": round(e["peak"]),
                                    "cause": e["cause"]} for e in exc],
        "stress_gate_decisions_by_bot_12_weeks": by_bot,
        "sequence_reversed": [{"window": s["window"], "frozen": round(s["pnl_frozen_order"] * 100, 2),
                               "reversed": round(s["pnl_reversed"] * 100, 2)} for s in seq],
        "sequence_mean_diff_pp": sum(s["pnl_reversed"] - s["pnl_frozen_order"] for s in seq if s["window"] != "crash") / len(weeks) * 100,
        "locked": {"samples_counted_in_study": sum(a["locked_samples"] for a in weeks),
                   "elapsed_hours_start_end": sum(a["locked_elapsed_hours"] for a in weeks),
                   "total_elapsed_hours": sum(a["elapsed_hours"] for a in weeks),
                   "samples_per_week": sorted({a["samples"] for a in weeks})},
    }
    (HERE / "data" / "audit_gate.json").write_text(json.dumps({"summary": summary, "windows": res}, indent=1, default=lambda o: o.item()))
    print(json.dumps(summary, indent=1, default=lambda o: o.item()))


if __name__ == "__main__":
    main()
