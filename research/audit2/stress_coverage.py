"""Stress coverage: how often did the REAL loss of a held book exceed Sentinel's stress estimate?

PRE-REGISTRATION (written 17 Dec 2026 before this script was first run; committed before any result existed).
The plan below is not edited after seeing results; any deviation is listed in the output under "deviations".

Question. Sentinel reprices every option leg with Black-Scholes at the leg's own implied vol (solved from Delta's
mark) and calls the worse of two instant scenarios, BTC -5% and BTC +5%, each with IV +10 vol points, the book's
"stress loss". The budget logic trusts that number. We have never checked it against what held books actually lost.

Sample (primary). The audit's continuous v3 run (research/audit/out/modes_E_v3_tqe.json, key "continuous": one
$40,000 account, 17 Sep - 10 Dec 2026, open trades then run to settlement): every hourly bar t at which the book held
at least one option leg. Book at t = every trade with t_fill <= t < exit_t (short call + short put, qty = -size
each); legs at or past settlement are dropped. Hours are the recorded BTC mark bars (MARK:BTCUSD), the run's clock.
Sample (secondary, reported separately, never pooled). The same for A_unmanaged (no control: both bots at 1 BTC
whenever flat), which holds a book in many more hours of the same period. Same model; only the books differ.

Predicted. supervisor.Book(positions, S0 = BTC mark at t, t0 = t), each leg priced from its recorded Delta mark at
t, then Book.unit_pnl(supervisor.ADMISSION) and supervisor.stress_of: the live supervisor's own maths and stress
set. Legs whose IV cannot be solved get the supervisor's flagged 30% fallback; hours with such a leg are counted and
coverage without them is reported as a sensitivity. Cross-check: predicted stress vs the stress the audit logged
for the same hour (study.scen_pnl, continuous.path.stress).

Realised. The book is frozen at t (no later stops, entries or exits: the stress number describes the book as held)
and revalued at t + h from RECORDED data only: each leg's Delta MARK:<symbol> hourly close at t + h; a leg that
settled at or before t + h is worth its payoff at the recorded BTC mark at settlement (the study's own settlement
rule). No model price enters the realised P&L. Realised loss = -(sum of qty x (value at t+h - mark at t)). Fees and
spreads are excluded (mark to mark). If a needed mark is missing the hour is skipped and counted by reason; hours
whose t + h lies past the data end are counted separately.

Horizons. h = 24 h (primary) and h = 4 h (secondary).

Metric. Coverage = share of sample hours with realised loss <= predicted stress loss. 95% CI by day-block bootstrap
(blocks = UTC calendar day of t; days resampled with replacement; 10,000 draws; seed 20261217; percentile interval).
Hours overlap and one trade spans several days, so the CI is also given with 3-day blocks (sensitivity), and the
number of distinct trades in the sample is reported: the effective sample is far smaller than the hour count.

Breaches (realised loss > predicted). Count; contiguous episodes; ratio realised loss / predicted stress (median,
max); BTC move over the horizon (end to end, and the largest absolute move inside it); each leg's IV change over the
horizon (IV solved from the recorded marks at t and t + h with supervisor.solve_iv; legs that settled inside the
horizon, or whose IV does not solve, are left out of the IV figure). The same BTC and IV figures for covered hours,
for contrast.

In-range check (pre-specified). Among hours whose end-to-end BTC move is within +-5% and in which no leg's IV rose by
more than 10 vol points, realised loss should essentially never exceed the stress: the scenarios bracket the move and
theta works for a short-option book. Breaches there would point at model error (smile/skew, stale or fallback IVs),
not at moves outside the scenario set. Reported as count and share.

Expected result (written before running). Most hours covered at 24 h, well above 90%, because +-5% with +10 IV
points is wide for one day of BTC and a short-option book earns about a day of theta. Coverage at 4 h higher still.
Breaches should be few, cluster in a handful of episodes (the hour count overstates their independence), and sit in
windows where BTC moved more than about 5% or IV jumped more than 10 points. Caveat stated in advance: the stress set
is an instant shock with no stated probability, so there is no nominal coverage level to hit; this test asks only
whether, in practice, the number the budget uses bounded what the held book lost over the next 4 h / 24 h.

Not comparable with a rival's "stress range held on 90.8% of 878 unseen trades": different sample, unit and horizon.

Data. Read-only and cache-only: data/raw (this checkout and the main checkout) and the main checkout's
research/cache/raw (the audit's read-through cache). A cache miss raises; no network call is made. Writes only
research/audit2/out/stress_coverage.json.
    .venv/bin/python research/audit2/stress_coverage.py
"""
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np

WALL0 = time.time()
ROOT = Path(__file__).resolve().parents[2]
MAIN = ROOT.parents[2] if ROOT.parent.name == "worktrees" else ROOT      # a .claude/worktrees/<name> checkout
OUT = Path(__file__).resolve().parent / "out" / "stress_coverage.json"
sys.path.insert(0, str(ROOT))

import marketdata  # noqa: E402

CACHE_DIRS = []
for d in (ROOT / "data" / "raw", MAIN / "data" / "raw", ROOT / "research" / "cache" / "raw",
          MAIN / "research" / "cache" / "raw"):
    if d.is_dir() and d not in CACHE_DIRS:
        CACHE_DIRS.append(d)


def _cache_only(path, params):
    key = hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
    for d in CACHE_DIRS:
        f = d / f"{key}.json"
        if f.exists():
            return json.loads(f.read_text())
    raise RuntimeError(f"cache miss (network disabled): {path} {params}")


marketdata._get = _cache_only

import study  # noqa: E402
import supervisor  # noqa: E402

DATA_END = 1797365269          # research/common.py DATA_END: the audit's fixed data end, 15 Dec 2026 20:07 UTC
HOUR, DAY = 3600, 86400
YEAR = 365 * DAY
HORIZONS = (24, 4)
SEED, DRAWS = 20261217, 10000
SAMPLES = {"E_v3_tqe": "primary", "A_unmanaged": "secondary"}


def utc(t):
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))


def intrinsic(kind, S, K):
    return max(0.0, S - K) if kind == "C" else max(0.0, K - S)


def iv_of(price, S, K, settle, t, kind):
    iv, _ = supervisor.solve_iv(price, S, K, (settle - t) / YEAR, kind)
    return iv


def held_hours(mk, trades, meta):
    """[(t, legs)] for every bar with at least one open, unsettled leg."""
    first = min(tr["t_fill"] for tr in trades)
    last = max(tr["exit_t"] for tr in trades)
    out = []
    for t in sorted(x for x in mk.und if first <= x < last):
        legs = []
        for tr in trades:
            if not (tr["t_fill"] <= t < tr["exit_t"]):
                continue
            for sym in (tr["call"], tr["put"]):
                o = meta[sym]
                if o["settle"] <= t:
                    continue
                legs.append({"sym": sym, "kind": o["contract_type"][0].upper(), "K": float(o["strike_price"]),
                             "settle": o["settle"], "qty": -tr["size"], "trade": tr["id"]})
        if legs:
            out.append((t, legs))
    return out


def evaluate_hour(mk, t, legs, h):
    """dict for one (hour, horizon), or (None, skip reason)."""
    und = mk.und
    t2 = t + h * HOUR
    if t2 > max(und):
        return None, "horizon past data end"
    S, S2 = und.get(t), und.get(t2)
    if S is None or S2 is None:
        return None, "BTC mark missing"
    pos, value_now, value_then, ivs = [], 0.0, 0.0, []
    for L in legs:
        m = mk.mark(L["sym"]).get(t)
        if m is None:
            return None, "option mark missing at t"
        if L["settle"] <= t2:
            Ss = und.get(L["settle"])
            if Ss is None:
                return None, "BTC mark missing at settlement"
            v2 = intrinsic(L["kind"], Ss, L["K"])
        else:
            v2 = mk.mark(L["sym"]).get(t2)
            if v2 is None:
                return None, "option mark missing at t+h"
            a, b = iv_of(m, S, L["K"], L["settle"], t, L["kind"]), iv_of(v2, S2, L["K"], L["settle"], t2, L["kind"])
            if a is not None and b is not None:
                ivs.append(round((b - a) * 100, 2))
        value_now += L["qty"] * m
        value_then += L["qty"] * v2
        pos.append({"id": L["sym"], "sym": L["sym"], "type": "option", "kind": L["kind"], "K": L["K"],
                    "settle": L["settle"], "qty": L["qty"], "mark": m})
    bk = supervisor.Book(pos, S, t)
    U, _ = bk.unit_pnl(supervisor.ADMISSION)
    stress, _ = supervisor.stress_of(U, bk.q)
    path = [und[u] for u in range(t + HOUR, t2 + HOUR, HOUR) if u in und]
    loss = -(value_then - value_now)
    return {"t": t, "stress": stress, "loss": loss, "covered": loss <= stress + 1e-9,
            "fallback_iv": bool(bk.flags), "btc_move": S2 / S - 1,
            "btc_max_abs_move": max(abs(x / S - 1) for x in path) if path else abs(S2 / S - 1),
            "iv_change_pts": ivs, "trades": sorted({L["trade"] for L in legs}), "legs": len(legs)}, None


def block_ci(rows, block_days):
    t = np.array([r["t"] for r in rows])
    ok = np.array([r["covered"] for r in rows], float)
    origin = (t.min() // DAY) * DAY
    blk = (t - origin) // (block_days * DAY)
    uniq, inv = np.unique(blk, return_inverse=True)
    n = np.bincount(inv).astype(float)
    c = np.bincount(inv, weights=ok)
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, len(uniq), size=(DRAWS, len(uniq)))
    cov = c[idx].sum(1) / n[idx].sum(1)
    return {"block_days": block_days, "blocks": int(len(uniq)),
            "ci95": [round(float(np.percentile(cov, 2.5)) * 100, 2), round(float(np.percentile(cov, 97.5)) * 100, 2)]}


def q(x, p):
    return round(float(np.percentile(x, p)), 4) if len(x) else None


def episodes(rows):
    br = [r for r in rows if not r["covered"]]
    eps, cur = [], []
    for r in br:
        if cur and r["t"] - cur[-1]["t"] > HOUR:
            eps.append(cur); cur = []
        cur.append(r)
    if cur:
        eps.append(cur)
    out = []
    for e in eps:
        w = max(e, key=lambda r: r["loss"] / max(r["stress"], 1e-9))
        out.append({"start_utc": utc(e[0]["t"]), "end_utc": utc(e[-1]["t"]), "hours": len(e),
                    "trades": sorted({x for r in e for x in r["trades"]}),
                    "worst_t_utc": utc(w["t"]), "worst_stress_usd": round(w["stress"], 2),
                    "worst_loss_usd": round(w["loss"], 2),
                    "worst_loss_over_stress": round(w["loss"] / max(w["stress"], 1e-9), 3),
                    "btc_move_pct": round(w["btc_move"] * 100, 2),
                    "btc_max_abs_move_pct": round(w["btc_max_abs_move"] * 100, 2),
                    "leg_iv_change_pts": w["iv_change_pts"], "fallback_iv": w["fallback_iv"]})
    return out


def contrast(rows):
    mv = [abs(r["btc_move"]) * 100 for r in rows]
    mx = [r["btc_max_abs_move"] * 100 for r in rows]
    iv = [max(r["iv_change_pts"]) for r in rows if r["iv_change_pts"]]
    return {"n": len(rows), "abs_btc_move_pct_median": q(mv, 50), "abs_btc_move_pct_p90": q(mv, 90),
            "share_abs_btc_move_over_5pct": round(sum(m > 5 for m in mv) / len(mv), 4) if mv else None,
            "btc_max_abs_move_pct_median": q(mx, 50),
            "max_leg_iv_change_pts_median": q(iv, 50), "max_leg_iv_change_pts_p90": q(iv, 90),
            "share_max_leg_iv_rise_over_10pts": round(sum(x > 10 for x in iv) / len(iv), 4) if iv else None}


def summarise(rows, skips, logged):
    n = len(rows)
    cov = sum(r["covered"] for r in rows)
    br = [r for r in rows if not r["covered"]]
    ratio = [r["loss"] / r["stress"] for r in rows if r["stress"] > 0]
    nofb = [r for r in rows if not r["fallback_iv"]]
    inr = [r for r in rows if abs(r["btc_move"]) <= 0.05 and all(x <= 10 for x in r["iv_change_pts"])]
    diffs = [abs(r["stress"] - logged[r["t"]]) for r in rows if logged.get(r["t"]) is not None]
    out = {"n_hours": n, "skipped": skips, "n_trades": len({x for r in rows for x in r["trades"]}),
           "period_utc": [utc(rows[0]["t"]), utc(rows[-1]["t"])] if rows else None,
           "covered_hours": cov, "coverage_pct": round(cov / n * 100, 2) if n else None,
           "ci_day_blocks": block_ci(rows, 1) if n else None, "ci_3day_blocks": block_ci(rows, 3) if n else None,
           "breaches": len(br), "breach_episodes": len(episodes(rows)),
           "loss_over_stress_all_hours": {"median": q(ratio, 50), "p90": q(ratio, 90), "p99": q(ratio, 99),
                                          "max": q(ratio, 100)},
           "breach_loss_over_stress": {"median": q([r["loss"] / r["stress"] for r in br if r["stress"] > 0], 50),
                                       "max": q([r["loss"] / r["stress"] for r in br if r["stress"] > 0], 100)},
           "breach_loss_minus_stress_usd": {"median": q([r["loss"] - r["stress"] for r in br], 50),
                                            "max": q([r["loss"] - r["stress"] for r in br], 100)},
           "breach_market": contrast(br), "covered_market": contrast([r for r in rows if r["covered"]]),
           "fallback_iv_hours": n - len(nofb),
           "coverage_pct_without_fallback_iv_hours": round(sum(r["covered"] for r in nofb) / len(nofb) * 100, 2) if nofb else None,
           "in_range_check": {"n_hours": len(inr), "breaches": sum(not r["covered"] for r in inr),
                              "coverage_pct": round(sum(r["covered"] for r in inr) / len(inr) * 100, 2) if inr else None},
           "cross_check_vs_logged_stress": {"hours_compared": len(diffs), "max_abs_diff_usd": q(diffs, 100),
                                            "hours_diff_over_1usd": sum(d > 1 for d in diffs)},
           "episodes": episodes(rows)}
    return out


def main():
    mk = study.Market(DATA_END)
    meta = {o["symbol"]: o for o in mk.opts}
    res = {"script": "research/audit2/stress_coverage.py", "stress_set": supervisor.ADMISSION,
           "model": "supervisor.Book + unit_pnl(ADMISSION) + stress_of (Black-Scholes at each leg's own IV)",
           "realised": "frozen book, recorded Delta marks at t and t+h; settled legs at intrinsic on the recorded BTC mark",
           "bootstrap": {"draws": DRAWS, "seed": SEED}, "data_end_utc": utc(DATA_END),
           "cache_dirs": [str(d.relative_to(MAIN)) if MAIN in d.parents else str(d) for d in CACHE_DIRS],
           "deviations": ["Added after the first run, validation only (no metric changed): "
                          "cross_check_realised_vs_audit_equity compares the frozen book's realised loss with the "
                          "audit's own equity change in windows with no fill, exit or settlement."],
           "caveats": ["The book is frozen: later stops, which would have cut some losses, are ignored.",
                       "Hours overlap and one trade spans many hours: the effective sample is the trade count.",
                       "Leg IV changes near expiry are unstable (short T), so the IV figures are indicative.",
                       "The stress set is an instant shock with no stated probability; there is no nominal coverage."],
           "samples": {}}
    for name, role in SAMPLES.items():
        run = json.loads((ROOT / "research" / "audit" / "out" / f"modes_{name}.json").read_text())["continuous"]
        logged = dict(zip(run["path"]["t"], run["path"]["stress"]))
        hours = held_hours(mk, run["trades"], meta)
        s = {"role": role, "source": f"research/audit/out/modes_{name}.json (continuous)",
             "trades_in_run": len(run["trades"]), "held_hours": len(hours), "horizons": {}}
        for h in HORIZONS:
            rows, skips = [], {}
            for t, legs in hours:
                r, why = evaluate_hour(mk, t, legs, h)
                if r is None:
                    skips[why] = skips.get(why, 0) + 1
                else:
                    rows.append(r)
            s["horizons"][f"{h}h"] = summarise(rows, skips, logged)
            # Added after the first run (validation only; changes no metric): in windows with no fill, exit or
            # settlement, the frozen book's realised loss must equal the audit's own equity change.
            eq = dict(zip(run["path"]["t"], run["path"]["equity"]))
            ev = {x for tr in run["trades"] for x in (tr["t_fill"], tr["exit_t"], tr["settle"])}
            d = [abs(r["loss"] + eq[r["t"] + h * HOUR] - eq[r["t"]]) for r in rows
                 if r["t"] in eq and r["t"] + h * HOUR in eq and not any(r["t"] < e <= r["t"] + h * HOUR for e in ev)]
            s["horizons"][f"{h}h"]["cross_check_realised_vs_audit_equity"] = {
                "windows_without_trade_events": len(d), "max_abs_diff_usd": q(d, 100)}
        res["samples"][name] = s
    res["runtime_s"] = round(time.time() - WALL0, 1)
    res["run_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, indent=1))
    for name, s in res["samples"].items():
        for hz, v in s["horizons"].items():
            print(name, hz, "n", v["n_hours"], "skips", v["skipped"], "coverage", v["coverage_pct"],
                  "CI(day)", v["ci_day_blocks"] and v["ci_day_blocks"]["ci95"],
                  "CI(3d)", v["ci_3day_blocks"] and v["ci_3day_blocks"]["ci95"],
                  "breaches", v["breaches"], "episodes", v["breach_episodes"], "trades", v["n_trades"])
    print("runtime_s", res["runtime_s"])


if __name__ == "__main__":
    main()
