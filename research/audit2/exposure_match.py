"""Task 1: is H_matched_v3 (fixed 0.05 BTC) matched to v3? And exploratory fixed-size controls matched to v3 on ONE
exposure metric at a time. EXPLORATORY, post hoc, in-sample (the 12 study weeks): a size is chosen by a 1-D search on
the matching metric only, never on P&L. Rules and accounting identical to H (research/audit2/fixed_run.py).

Matching metrics, all on the common period (17 Sep 00:00 -> 10 Dec 00:00 UTC, the 2,017 hourly points every
continuous path shares), averaged over ALL hours (flat hours count as 0):
  (a) btc     time-weighted BTC position size: engine timeline 'size_held' = sum over the two bots of the bot's
              per-leg position size (BTC). Gross over legs is exactly 2x this for every policy (all positions are a
              call + a put of equal size), so the matching ratio is the same either way. Same column as the
              handover's "Avg BTC held (all hours)".
  (b) stress  engine timeline 'stress' = -min over SCEN [(-5%, +10 vol), (+5%, +10 vol)] of the Black-Scholes P&L of
              all open legs (the v2/v3 joint-stress measure), $; 0 when flat.
  (c) notional time-weighted open option notional, $ = sum over open legs |qty| x BTC mark = 2 x size_held x S_t.
Search: s <- s x target / metric(s), from s = 0.05, on a 0.001 BTC grid (Delta's contract size), until the size
repeats; then the two grid neighbours are also run and the smallest |error| is kept.
    .venv/bin/python research/audit2/exposure_match.py      # writes research/audit2/out/exposure_match.json
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402
from fixed_run import market, run_size  # noqa: E402

COMMON_END = 1796860800   # 2026-12-10 00:00 UTC; checked below against every saved path (see common_endpoint.py)


def metrics(t, size_held, stress, S):
    t = np.asarray(t); k = int(np.searchsorted(t, COMMON_END)) + 1
    assert t[k - 1] == COMMON_END
    sh = np.asarray(size_held[:k], float); st = np.asarray([0.0 if x is None else x for x in stress[:k]], float)
    S = np.asarray(S[:k], float)
    return {"btc": float(sh.mean()), "stress": float(st.mean()), "notional": float((2 * sh * S).mean()),
            "n_hours": k, "hours_in_market": int((sh > 0).sum())}


def outcome(eq, t, trades):
    t = np.asarray(t); k = int(np.searchsorted(t, COMMON_END)) + 1
    e = float(eq[k - 1]); f = lib.fees(trades, COMMON_END)
    return {"equity_end": round(e, 2), "return_pct": round((e / lib.START - 1) * 100, 2),
            "mdd_pct": round(lib.mdd(eq[:k]) * 100, 2), "trades": f["trades_filled"],
            "delta_fees_usd": round(f["delta_fees_usd"], 2), "option_notional_usd": round(f["option_notional_usd"])}


def run_metrics(s):
    r = run_size(s); p = r["path"]
    return metrics(p["t"], p["size_held"], p["stress"], p["S"]), outcome(p["equity"], p["t"], r["trades"]), r


def main():
    t_start = time.time()
    mk = market()
    E = lib.load_cont("E_v3_tqe"); H = lib.load_cont("H_matched_v3")
    target = metrics(E["path"]["t"], E["path"]["size_held"], E["path"]["stress"], [mk.und[x] for x in E["path"]["t"]])
    hm = metrics(H["path"]["t"], H["path"]["size_held"], H["path"]["stress"], [mk.und[x] for x in H["path"]["t"]])
    out = {"doc": __doc__, "common_end_ts": COMMON_END,
           "v3_E": {"metrics": target, "outcome": outcome(E["path"]["equity"], E["path"]["t"], E["trades"])},
           "H_0.05": {"metrics": hm, "outcome": outcome(H["path"]["equity"], H["path"]["t"], H["trades"]),
                      "ratio_v3_over_H": {m: target[m] / hm[m] for m in ("btc", "stress", "notional")},
                      "in_market_hours_share_v3_vs_H": [target["hours_in_market"] / target["n_hours"],
                                                        hm["hours_in_market"] / hm["n_hours"]]},
           "matched": {}, "evaluated_sizes": {}}
    for m in ("btc", "stress", "notional"):
        tried = {}
        s = 0.05
        for _ in range(8):
            s = round(s, 3)
            if s in tried:
                break
            mm, oc, _ = run_metrics(s); tried[s] = mm[m]
            s = s * target[m] / mm[m]
        best = min(tried, key=lambda x: abs(tried[x] / target[m] - 1))
        for nb in (round(best - 0.001, 3), round(best + 0.001, 3)):
            if nb not in tried and nb > 0:
                mm, _, _ = run_metrics(nb); tried[nb] = mm[m]
        best = min(tried, key=lambda x: abs(tried[x] / target[m] - 1))
        mm, oc, _ = run_metrics(best)
        out["evaluated_sizes"][m] = {f"{k:.3f}": v for k, v in sorted(tried.items())}
        out["matched"][m] = {"size_btc_per_bot": best, "matching_metric": m, "target_v3": target[m],
                             "achieved": mm[m], "matching_error_pct": (mm[m] / target[m] - 1) * 100,
                             "all_metrics": mm,
                             "error_on_other_metrics_pct": {k: (mm[k] / target[k] - 1) * 100
                                                            for k in ("btc", "stress", "notional")},
                             "outcome": oc}
        print(m, best, f"err {(mm[m] / target[m] - 1) * 100:+.2f}%", json.dumps(oc), flush=True)
    out["seconds"] = round(time.time() - t_start, 1)
    (lib.OUT / "exposure_match.json").write_text(json.dumps(out, indent=1))
    print("v3", json.dumps(target)); print("H", json.dumps(hm)); print(json.dumps(out["H_0.05"]["ratio_v3_over_H"]))


if __name__ == "__main__":
    main()
