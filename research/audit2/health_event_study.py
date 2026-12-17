"""Out-of-sample event study: does Sentinel's market-health lock come BEFORE bigger BTC moves, or only after them?

PRE-REGISTRATION. This docstring was written before the first run of this script and is not edited after any
outcome was seen. Thresholds (40, 70, 3x, 3 %) are the app's own and are not tuned. Its SHA-256 is stored in the
output so a later edit is detectable.

Question. When health < 40 (a top-1 % hour by construction) Sentinel locks new short-volatility risk. Does that
state carry information about the NEXT 24 h beyond what a naive rule knows, or does it only react to the last move?

Data. data/btc_1h.json, 10,000 contiguous hourly BTCUSD candles (read-only); `time` is the candle's open time.
Bar i is known at its close; health at i may use closes[:i+1] only.

1. Out-of-sample health. Walk forward in non-overlapping 30-day blocks: i0 = 90*24, 90*24 + 720, ...; the last
   block may be shorter. For each block, MarketHealth(closes[:i0+len], fit=slice(i0-90*24, i0-30*24),
   calib=slice(i0-30*24, i0)) exactly as server.py / forward.py build it, and health = mh.at(i)["health"] (rounded
   to 0.1 as the app returns it) for every bar i in the block. Fit and calibration data always end before the block.
   Causality checks (run, reported, must pass): (a) features(closes[:k+1]) equals features(closes)[:k+1]
   bit-for-bit at 8 check bars; (b) at the same bars, MarketHealth built on closes[:k+1] gives the identical at(k)
   and changepoint value as the block build, so nothing after bar k leaks into health at k. Sensitivity check
   (reported, not used): rebuild each block on only the last 125 days before i0 (the app's live window), compare.
2. Outcomes at bar i (all strictly after i): fwd24 = sqrt(sum of squared hourly log returns over bars i+1..i+24);
   fwd6 the same over i+1..i+6; big24 = 1 if max_j |close[j]/close[i] - 1| >= 3 % for j in i+1..i+24 (closes only).
   Normalised by what was known at i: ratio24 = fwd24 / (slow[i] * sqrt(24)), ratio6 = fwd6 / (slow[i] * sqrt(6)),
   slow = health.features()['slow'] (EWMA hourly vol, half-life 72 h, which includes bar i's own return). Bars whose
   24-h outcome runs past the end of the data are dropped from every statistic.
3. Groups: LOCK health < 40; WATCH 40 <= health < 70; NORMAL health >= 70; ALARM = LOCK or WATCH.
4. Naive baseline (no AI): SHOCK = shock feature > 3, i.e. |log return at i| > 3 x the previous bar's slow vol.
   Also reported: LOCK_not_SHOCK (does the vol-ratio / changepoint part add anything beyond one big candle?),
   SHOCK_not_LOCK, ALL.
5. Per group: hours, episodes (a run of consecutive flagged hours = 1), mean and median ratio24 and ratio6, big24
   rate, and (descriptive) mean/median raw fwd24 in %. Uncertainty: block bootstrap over whole UTC days (day of the
   candle open time), resampled with replacement, 2,000 resamples, numpy default_rng(7). Intervals are the 2.5 and
   97.5 percentiles. Bootstrapped, for g in LOCK, SHOCK, LOCK_not_SHOCK, WATCH against NORMAL: difference in mean
   ratio24, ratio of mean ratio24 (g / NORMAL, the "times as volatile" figure) and difference in big24 rate; plus
   LOCK minus SHOCK (mean ratio24 and big24). Sensitivity (pre-declared, reported, headline unchanged): the same
   bootstrap with 7-day blocks, default_rng(7).
6. Early warning. A big-move event = a run of consecutive hours with big24 = 1; it starts at the run's first hour.
   Over events whose start hour s is NORMAL and whose hours s-24..s-1 are all evaluated: hit rate = share with at
   least one ALARM hour in s-24..s-1 (Wilson 95 % interval). Chance level = the same share over ALL NORMAL hours.
   Alarm cost = share of all evaluated hours that are ALARM. The same three numbers with SHOCK as the alarm. An
   hour-level version (every NORMAL hour with big24 = 1) is reported too.
7. Verdict rule (fixed now). X, Y, Z = mean ratio24 of LOCK, SHOCK, LOCK_not_SHOCK divided by NORMAL's, with
   day-bootstrap 95 % CIs. If X's CI includes 1: no reliable sign the lock precedes bigger moves. If X's upper
   bound is below 1: lock hours were followed by LESS volatility than normal hours. Else, if
   LOCK_not_SHOCK has < 5 episodes: too few lock hours without a big candle to tell whether the lock adds anything
   beyond it. Else if Z's lower bound > 1: the non-shock parts add information beyond one big candle. Else: no
   reliable evidence the lock adds anything beyond a plain big-candle rule. The sentence states X, Y and Z.
Outputs: research/audit2/out/health_event_study.json and .md. Nothing else is written; no network; no existing
file is changed.
"""
import hashlib
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.dont_write_bytecode = True                        # leave the repo's __pycache__ alone
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from health import MarketHealth, features  # noqa: E402  (read-only import; health.py is not modified)

OUT = Path(__file__).resolve().parent / "out"
DATA = ROOT / "data" / "btc_1h.json"

DAY = 24
FIRST, BLOCK = 90 * DAY, 30 * DAY
LOCK_T, WATCH_T, SHOCK_T, BIG = 40.0, 70.0, 3.0, 0.03
H_LONG, H_SHORT = 24, 6
NBOOT, SEED, MIN_EPISODES = 2000, 7, 5
APP_WINDOW = 125 * DAY


def utc(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(t)))


def build(closes, i0, end, offset=0):
    """MarketHealth as server.py / forward.py build it, on closes[offset:end], fit 90..30 days and calib 30..0 days before i0."""
    j0 = i0 - offset
    return MarketHealth(closes[offset:end], slice(j0 - 90 * DAY, j0 - 30 * DAY), slice(j0 - 30 * DAY, j0))


def label(h):
    return "LOCK" if h < LOCK_T else "WATCH" if h < WATCH_T else "NORMAL"


def episodes(m):
    m = np.asarray(m, bool)
    return int(m[0]) + int(np.sum(m[1:] & ~m[:-1])) if len(m) else 0


def wilson(k, n, z=1.96):
    if n == 0:
        return [None, None]
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(c - h, 4), round(c + h, 4)]


def rnd(x, k=4):
    return None if x is None or not np.isfinite(x) else round(float(x), k)


def main():
    t_start = time.time()
    prereg = __doc__.strip()
    rows = json.loads(DATA.read_text())
    times = np.array([r["time"] for r in rows], dtype=np.int64)
    closes = np.array([r["close"] for r in rows], dtype=float)
    N = len(closes)
    assert np.all(np.diff(times) == 3600), "bars are not contiguous hourly"
    feats = features(closes)

    # ---- 1. walk-forward, out-of-sample health ------------------------------------------------------------------
    blocks, i0 = [], FIRST
    while i0 < N:
        blocks.append((i0, min(i0 + BLOCK, N))); i0 += BLOCK
    H = np.full(N, np.nan); TOP = [None] * N; built = {}
    block_info = []
    for (i0, end) in blocks:
        mh = build(closes, i0, end); built[i0] = mh
        for i in range(i0, end):
            a = mh.at(i); H[i] = a["health"]; TOP[i] = a["top"]
        hb = H[i0:end]
        block_info.append({"i0": i0, "bars": end - i0, "start_utc": utc(times[i0]), "end_utc": utc(times[end - 1]),
                           "lock_share": rnd(np.mean(hb < LOCK_T)), "watch_share": rnd(np.mean((hb >= LOCK_T) & (hb < WATCH_T)))})
    t_walk = time.time() - t_start

    # ---- causality checks ---------------------------------------------------------------------------------------
    rng = np.random.default_rng(SEED)
    check_bars = sorted({FIRST, blocks[1][0] - 1, blocks[-1][0]} | {int(x) for x in rng.integers(FIRST, N, 5)})
    feat_ok, mh_ok, mh_detail = True, True, []
    for k in check_bars:
        fp = features(closes[:k + 1])
        for key in fp:
            if not np.array_equal(fp[key], feats[key][:k + 1]):
                feat_ok = False
        i0 = max(b for b, _ in blocks if b <= k)
        pre = build(closes, i0, k + 1)
        a_pre, a_blk = pre.at(k), built[i0].at(k)
        same = a_pre == a_blk and pre.f["changepoint"][k] == built[i0].f["changepoint"][k]
        mh_ok &= same
        mh_detail.append({"bar": k, "utc": utc(times[k]), "health_prefix_only": a_pre["health"],
                          "health_block_build": a_blk["health"], "identical": bool(same)})
    assert feat_ok and mh_ok, "causality check failed"
    diffs, agree, n_app = [], 0, 0
    for (i0, end) in blocks:
        off = i0 - APP_WINDOW
        if off < 0:
            continue
        mh_app = build(closes, i0, end, offset=off)
        for i in range(i0, end):
            h = mh_app.at(i - off)["health"]
            diffs.append(abs(h - H[i])); agree += label(h) == label(H[i]); n_app += 1
    diffs = np.array(diffs)

    # ---- 2. outcomes --------------------------------------------------------------------------------------------
    r, slow, shock = feats["r"], feats["slow"], feats["shock"]
    last = N - 1 - H_LONG
    ev = np.arange(FIRST, last + 1); M = len(ev)
    cs = np.concatenate([[0.0], np.cumsum(r ** 2)])          # cs[k] = sum r[0..k-1]^2
    fwd24 = np.sqrt(cs[ev + 1 + H_LONG] - cs[ev + 1])
    fwd6 = np.sqrt(cs[ev + 1 + H_SHORT] - cs[ev + 1])
    ratio24 = fwd24 / (slow[ev] * math.sqrt(H_LONG))
    ratio6 = fwd6 / (slow[ev] * math.sqrt(H_SHORT))
    win = np.lib.stride_tricks.sliding_window_view(closes, H_LONG + 1)[ev]   # closes[i..i+24]
    big24 = (np.abs(win[:, 1:] / win[:, :1] - 1).max(axis=1) >= BIG).astype(float)

    # ---- 3/4. groups ----------------------------------------------------------------------------------------------
    h = H[ev]; sh = shock[ev] > SHOCK_T
    G = {"ALL": np.ones(M, bool), "NORMAL": h >= WATCH_T, "WATCH": (h >= LOCK_T) & (h < WATCH_T), "LOCK": h < LOCK_T,
         "ALARM": h < WATCH_T, "SHOCK": sh}
    G["LOCK_not_SHOCK"] = G["LOCK"] & ~sh
    G["SHOCK_not_LOCK"] = sh & ~G["LOCK"]

    # ---- 5. per-group stats -------------------------------------------------------------------------------------
    def summarize(m):
        n = int(m.sum())
        if n == 0:
            return {"hours": 0, "episodes": 0}
        return {"hours": n, "episodes": episodes(m), "share_of_hours": rnd(n / M),
                "ratio24_mean": rnd(ratio24[m].mean()), "ratio24_median": rnd(np.median(ratio24[m])),
                "ratio6_mean": rnd(ratio6[m].mean()), "ratio6_median": rnd(np.median(ratio6[m])),
                "big24_rate": rnd(big24[m].mean()),
                "fwd24_mean_pct": rnd(100 * fwd24[m].mean(), 3), "fwd24_median_pct": rnd(100 * np.median(fwd24[m]), 3)}

    groups = {g: summarize(m) for g, m in G.items()}
    drivers = {g: {k: int(sum(1 for i in ev[G[g]] if TOP[i] == k)) for k in MarketHealth.FEATS} for g in ("LOCK", "WATCH")}

    # bootstrap
    day = (times[ev] // 86400); day = day - day.min()
    comps = ["LOCK", "SHOCK", "LOCK_not_SHOCK", "WATCH"]

    def boot(block_id):
        rg = np.random.default_rng(SEED)
        nb = int(block_id.max()) + 1
        W = np.stack([np.bincount(rg.integers(0, nb, nb), minlength=nb) for _ in range(NBOOT)]).astype(float)
        m24, mbig = {}, {}
        for g in comps + ["NORMAL"]:
            m = G[g].astype(float)
            c = W @ np.bincount(block_id, weights=m, minlength=nb)
            with np.errstate(invalid="ignore", divide="ignore"):
                m24[g] = (W @ np.bincount(block_id, weights=ratio24 * m, minlength=nb)) / c
                mbig[g] = (W @ np.bincount(block_id, weights=big24 * m, minlength=nb)) / c

        def ci(v, null):
            v = v[np.isfinite(v)]
            return {"ci95": [rnd(np.percentile(v, 2.5)), rnd(np.percentile(v, 97.5))], "valid_resamples": int(len(v)),
                    "share_at_or_below_null": rnd(np.mean(v <= null))}
        out = {}
        for g in comps:
            out[f"{g}_vs_NORMAL"] = {"ratio24_mean_times": ci(m24[g] / m24["NORMAL"], 1.0),
                                     "ratio24_mean_diff": ci(m24[g] - m24["NORMAL"], 0.0),
                                     "big24_rate_diff": ci(mbig[g] - mbig["NORMAL"], 0.0)}
        out["LOCK_minus_SHOCK"] = {"ratio24_mean_diff": ci(m24["LOCK"] - m24["SHOCK"], 0.0),
                                   "big24_rate_diff": ci(mbig["LOCK"] - mbig["SHOCK"], 0.0)}
        return out

    def point(g):
        a, b = groups[g], groups["NORMAL"]
        return {"ratio24_mean_times": rnd(a["ratio24_mean"] / b["ratio24_mean"]),
                "ratio24_mean_diff": rnd(a["ratio24_mean"] - b["ratio24_mean"]),
                "big24_rate_diff": rnd(a["big24_rate"] - b["big24_rate"])}

    bd, bw = boot(day), boot(day // 7)
    comparisons = {}
    for g in comps:
        k = f"{g}_vs_NORMAL"
        comparisons[k] = {m: dict(point=point(g)[m], **bd[k][m], ci95_7day_blocks=bw[k][m]["ci95"]) for m in bd[k]}
    k = "LOCK_minus_SHOCK"
    comparisons[k] = {"ratio24_mean_diff": dict(point=rnd(groups["LOCK"]["ratio24_mean"] - groups["SHOCK"]["ratio24_mean"]),
                                                **bd[k]["ratio24_mean_diff"], ci95_7day_blocks=bw[k]["ratio24_mean_diff"]["ci95"]),
                      "big24_rate_diff": dict(point=rnd(groups["LOCK"]["big24_rate"] - groups["SHOCK"]["big24_rate"]),
                                              **bd[k]["big24_rate_diff"], ci95_7day_blocks=bw[k]["big24_rate_diff"]["ci95"])}

    # ---- 6. early warning ---------------------------------------------------------------------------------------
    big = big24.astype(bool)
    starts = np.array([p for p in range(M) if big[p] and (p == 0 or not big[p - 1])], dtype=int)

    def prior_any(flag):                                       # any flag in positions p-24..p-1 (p >= 24)
        c = np.concatenate([[0], np.cumsum(flag.astype(int))])
        out = np.zeros(M, bool); p = np.arange(H_LONG, M)
        out[p] = (c[p] - c[p - H_LONG]) > 0
        return out

    def warning(flag, name):
        pa = prior_any(flag)
        ok = np.arange(M) >= H_LONG
        ns = starts[(starts >= H_LONG) & G["NORMAL"][starts]]
        k = int(pa[ns].sum()); n = len(ns)
        base = G["NORMAL"] & ok
        hours = base & big
        return {"alarm": name, "alarm_cost_share_of_hours": rnd(flag.mean()),
                "events_starting_in_NORMAL": n, "preceded_by_alarm_within_24h": k,
                "hit_rate": rnd(k / n) if n else None, "hit_rate_wilson95": wilson(k, n),
                "chance_rate_all_NORMAL_hours": rnd(pa[base].mean()),
                "lift_vs_chance": rnd((k / n) / pa[base].mean()) if n and pa[base].mean() > 0 else None,
                "hour_level": {"NORMAL_hours_with_big24": int(hours.sum()), "hit_rate": rnd(pa[hours].mean())}}

    valid_starts = starts[starts >= H_LONG]
    early = {"events_total": int(len(valid_starts)),
             "events_by_start_group": {g: int(G[g][valid_starts].sum()) for g in ("NORMAL", "WATCH", "LOCK")},
             "LOCK_or_WATCH": warning(G["ALARM"], "LOCK or WATCH (health < 70)"),
             "SHOCK": warning(G["SHOCK"], "SHOCK (|return| > 3x slow vol)")}

    # ---- 7. verdict (rule fixed in the docstring) ---------------------------------------------------------------
    def tri(g):
        c = comparisons[f"{g}_vs_NORMAL"]["ratio24_mean_times"]
        return c["point"], c["ci95"][0], c["ci95"][1]
    X, a, b = tri("LOCK"); Y, c_, d = tri("SHOCK"); Z, e, f = tri("LOCK_not_SHOCK")
    if a <= 1 <= b:
        clause = "there is no reliable sign that the lock precedes bigger moves"
    elif b < 1:
        clause = "lock hours were followed by less volatility than normal hours, not more"
    elif groups["LOCK_not_SHOCK"]["episodes"] < MIN_EPISODES:
        clause = "there are too few lock hours without a big candle to tell whether the lock adds anything beyond it"
    elif e > 1:
        clause = "the vol-ratio and changepoint parts of the lock add information beyond a single big candle"
    else:
        clause = "there is no reliable evidence that the lock adds anything beyond a plain big-candle rule"
    verdict = (f"After a lock hour (health < 40) the next 24 h were {X:.2f} times as volatile as after a normal hour, "
               f"each measured against its own trailing 72-h volatility (95% CI {a:.2f} to {b:.2f}); a plain big-candle "
               f"rule scored {Y:.2f} ({c_:.2f} to {d:.2f}) and lock hours with no big candle scored {Z:.2f} "
               f"({e:.2f} to {f:.2f}), so {clause}.")

    runtime = round(time.time() - t_start, 1)
    out = {
        "title": "Does the health lock precede bigger moves? Out-of-sample event study",
        "script": "research/audit2/health_event_study.py",
        "preregistration": prereg,
        "preregistration_sha256": hashlib.sha256(prereg.encode()).hexdigest(),
        "data": {"file": "data/btc_1h.json", "bars": N, "first_bar_open_utc": utc(times[0]),
                 "last_bar_open_utc": utc(times[-1]),
                 "evaluated_first_bar_open_utc": utc(times[ev[0]]), "evaluated_last_bar_open_utc": utc(times[ev[-1]]),
                 "evaluated_hours": M, "evaluated_utc_days": int(day.max()) + 1,
                 "note": "evaluated bars start after 90 days of fit + calibration history and stop 24 h before the data end"},
        "blocks": block_info,
        "causality": {"features_prefix_identical": bool(feat_ok), "health_prefix_identical": bool(mh_ok),
                      "check_bars": mh_detail,
                      "app_125_day_window_sensitivity": {"bars_compared": n_app, "max_abs_health_diff": rnd(diffs.max(), 2),
                                                         "mean_abs_health_diff": rnd(diffs.mean(), 3),
                                                         "group_label_agreement": rnd(agree / n_app)},
                      "note": ("features() uses only closes[:i+1] (EWMAs are sequential, shock divides by the previous bar's "
                               "slow vol); BOCPD is a sequential filter; fit/calibration slices end before each block. "
                               "slow[i] used as the outcome denominator includes bar i's own return, which slightly "
                               "lowers ratio24 for big-candle hours (conservative for SHOCK and LOCK).")},
        "groups": groups,
        "lock_watch_top_driver_hours": drivers,
        "comparisons": comparisons,
        "bootstrap": {"unit": "UTC day (candle open time)", "resamples": NBOOT, "seed": SEED,
                      "sensitivity_unit": "7 consecutive UTC days"},
        "early_warning": early,
        "verdict": verdict,
        "runtime_seconds": runtime, "runtime_walk_forward_seconds": round(t_walk, 1),
    }
    (OUT / "health_event_study.json").write_text(json.dumps(out, indent=1))

    # ---- markdown (plain English, < 250 words) ------------------------------------------------------------------
    names = [("NORMAL", "Normal, 70+"), ("WATCH", "Watch, 40-70"), ("LOCK", "Lock, under 40"),
             ("SHOCK", "Big candle, 3x+ vol"), ("LOCK_not_SHOCK", "Lock, no big candle")]
    tbl = ["Hour | Hours (runs) | Next-24h vol vs normal | 3% move, 24 h", "---|---|---|---"]
    for g, nm in names:
        s = groups[g]
        tbl.append(f"{nm} | {s['hours']} ({s['episodes']}) | "
                   f"{s['ratio24_mean'] / groups['NORMAL']['ratio24_mean']:.2f}x | {100 * s['big24_rate']:.0f}%")
    ew, ws = early["LOCK_or_WATCH"], comparisons["LOCK_vs_NORMAL"]["ratio24_mean_times"]["ci95_7day_blocks"]
    gap = comparisons["LOCK_vs_NORMAL"]["big24_rate_diff"]["ci95"]
    gap_txt = "is not significant" if gap[0] <= 0 <= gap[1] else "is significant"
    md = f"""# Does the lock come before bigger moves?

Health was refit every 30 days on the prior 90 days only (thresholds fixed in advance), so all {M} hours ({out['data']['evaluated_first_bar_open_utc'][:10]} to {out['data']['evaluated_last_bar_open_utc'][:10]}) are out-of-sample.

{chr(10).join(tbl)}

**Verdict:** {verdict}

**Early warning:** of {ew['events_starting_in_NORMAL']} big moves starting in a normal hour, {100 * ew['hit_rate']:.0f}% had a lock or watch hour in the prior 24 h; chance is {100 * ew['chance_rate_all_NORMAL_hours']:.0f}%. Lock plus watch costs {100 * ew['alarm_cost_share_of_hours']:.1f}% of hours.

**Limits:** one asset, ~13 months; overlapping 24-h windows (7-day-block bootstrap: {ws[0]:.2f} to {ws[1]:.2f}); the lock's 3%-move gap {gap_txt} ({100 * gap[0]:+.0f} to {100 * gap[1]:+.0f} points); volatility clusters, so any big-move detector looks somewhat predictive, hence the big-candle baseline.
"""
    (OUT / "health_event_study.md").write_text(md)
    print(json.dumps({"verdict": verdict, "groups": groups, "comparisons": comparisons, "early_warning": early,
                      "causality": out["causality"]["app_125_day_window_sensitivity"], "runtime_s": runtime}, indent=1))
    print("md words (all tokens):", len(md.split()), "| excluding table pipes:", len([w for w in md.split() if set(w) - set("|-")]))


if __name__ == "__main__":
    main()
