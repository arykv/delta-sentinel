"""Task 2 + 3: every audited continuous-account policy cut at ONE common end timestamp, same mark convention, same
fee definition. Reads research/audit/out/modes_<policy>.json["continuous"] only (no simulation).

Common end = the earliest final timestamp among the 10 saved paths (every path starts 17 Sep 2026 00:00 UTC on the
same hourly grid; the check that all paths share the grid up to that point is asserted below).
Mark convention = the engine's hourly equity: cash + sum(qty x last mark), no exit cost (identical for every policy).
Fees = delta_case.py's rule and the rates recorded in data/delta_case.json, restricted to events at or before the
common end (research/audit2/lib.py: fees()). Sensitivity for positions still open at the common end: buy-back at
mark x (1 + 1.5%) (the engine's stop-fill cost), reported separately.
    .venv/bin/python research/audit2/common_endpoint.py      # writes research/audit2/out/common_endpoint.json
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402


def main():
    paths = {n: lib.load_cont(n) for n in lib.MODES}
    ends = {n: p["path"]["t"][-1] for n, p in paths.items()}
    ce = min(ends.values())
    k = None
    for n, p in paths.items():
        t = p["path"]["t"]
        kk = t.index(ce) + 1
        assert k is None or kk == k, n
        k = kk
        assert t[:k] == paths["E_v3_tqe"]["path"]["t"][:k], n
    rates = lib.fee_rates()
    rows = {}
    for n, p in paths.items():
        eq = p["path"]["equity"]; tr = p["trades"]
        f = lib.fees(tr, ce, rates); f_full = lib.fees(tr, None, rates)
        open_at_end = [x for x in tr if x["t_fill"] <= ce and x["exit_t"] > ce]
        rows[n] = {"equity_end": eq[k - 1], "return_pct": round((eq[k - 1] / lib.START - 1) * 100, 2),
                   "mdd_pct": round(lib.mdd(eq[:k]) * 100, 2), "trades": f["trades_filled"],
                   "trades_closed_by_end": sum(1 for x in tr if x["exit_t"] <= ce),
                   "trades_open_at_end": len(open_at_end),
                   "delta_fees_usd": round(f["delta_fees_usd"], 2),
                   "delta_fees_entry_usd": round(f["delta_fees_entry_usd"], 2),
                   "delta_fees_exit_est_usd": round(f["delta_fees_exit_est_usd"], 2),
                   "option_notional_usd": round(f["option_notional_usd"]),
                   "own_end_ts": ends[n], "own_end_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(ends[n])),
                   "own_end_equity": round(p["final"], 2), "own_end_return_pct": round((p["final"] / lib.START - 1) * 100, 2),
                   "own_end_mdd_pct": round(p["stats"]["mdd"] * 100, 2), "own_end_trades": len(tr),
                   "own_end_delta_fees_usd": round(f_full["delta_fees_usd"], 2),
                   "own_end_option_notional_usd": round(f_full["option_notional_usd"])}
        if open_at_end:
            from fixed_run import market
            mk = market(); liab = 0.0; legs = []
            for x in open_at_end:
                for sym in (x["call"], x["put"]):
                    m = mk.mark(sym); tt = max(t for t in m if t <= ce)
                    liab += x["size"] * m[tt]; legs.append({"sym": sym, "mark_t": tt, "mark": m[tt], "size": x["size"]})
            rows[n]["open_legs_at_end"] = legs
            rows[n]["open_liability_at_mark_usd"] = round(liab, 2)
            rows[n]["equity_end_if_bought_back_at_mark_plus_1.5pct"] = round(eq[k - 1] - 0.015 * liab, 2)
    E = rows["E_v3_tqe"]
    fee_cmp = {n: {"fees_usd": r["delta_fees_usd"], "minus_v3_usd": round(r["delta_fees_usd"] - E["delta_fees_usd"], 2),
                   "notional_usd": r["option_notional_usd"],
                   "notional_given_up_by_v3_pct": round((1 - E["option_notional_usd"] / r["option_notional_usd"]) * 100, 1)
                   if r["option_notional_usd"] else None,
                   "own_end_minus_v3_usd": round(r["own_end_delta_fees_usd"] - E["own_end_delta_fees_usd"], 2)}
               for n, r in rows.items()}
    out = {"doc": __doc__, "common_end_ts": ce, "common_end_utc": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ce)),
           "start_utc": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(paths["E_v3_tqe"]["path"]["t"][0])),
           "n_hourly_points": k, "fee_rates": rates, "policies": rows, "fees_vs_v3": fee_cmp,
           "fees_v3_vs_A_usd": round(rows["A_unmanaged"]["delta_fees_usd"] - E["delta_fees_usd"], 2),
           "A_extra_hours_beyond_common_end": (ends["A_unmanaged"] - ce) // 3600}
    (lib.OUT / "common_endpoint.json").write_text(json.dumps(out, indent=1))
    print("common end", out["common_end_utc"], ce, "points", k)
    for n, r in rows.items():
        print(f"{n:20s} eq {r['equity_end']:>10,.2f} ret {r['return_pct']:+7.2f}% mdd {r['mdd_pct']:7.2f}% trades {r['trades']:>3} "
              f"fees {r['delta_fees_usd']:>7.2f} notional {r['option_notional_usd']:>9,} | own end {r['own_end_utc']} "
              f"eq {r['own_end_equity']:,.2f} ret {r['own_end_return_pct']:+.2f}% mdd {r['own_end_mdd_pct']:.2f}%")
    print("fees A - v3 (common):", out["fees_v3_vs_A_usd"])
    print(json.dumps({n: v for n, v in rows["A_unmanaged"].items() if "open" in n or "bought" in n}))


if __name__ == "__main__":
    main()
