"""Adaptive stress: linear quantile regression (tau = 0.99) of the next-24 h absolute BTC move, vs the fixed 5% shock.

Pre-registered in research/audit2/adaptive_stress.md (committed before this script was first run).
Reads data/btc_1h.json only. Writes research/audit2/out/adaptive_stress.json and data/adaptive_stress_model.json.
    .venv/bin/python research/audit2/adaptive_stress.py
"""
import json
import time
from pathlib import Path

import numpy as np
from scipy.optimize import linprog

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "out" / "adaptive_stress.json"
MODEL = ROOT / "data" / "adaptive_stress_model.json"
TAU, H, LOOK, TRAIN_FRAC, EMBARGO = 0.99, 24, 168, 0.70, 24
FIXED, SIMILAR = 0.05, 0.055
SEED, DRAWS = 20261217, 10000
NAMES = ["intercept", "abs_r_1h", "rv_6h", "rv_24h", "rv_168h", "range_24h", "abs_move_24h"]


def utc(t):
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(t)))


def features(close, high, low, t):
    """Feature row at index t from candles 0..t only (same definition as adaptive_stress.features)."""
    r = np.diff(np.log(close[t - LOOK:t + 1]))          # last 168 hourly log returns, ending at t
    return [1.0, abs(r[-1]), float(np.sqrt((r[-6:] ** 2).sum())), float(np.sqrt((r[-24:] ** 2).sum())),
            float(np.sqrt((r ** 2).sum())),
            float((high[t - 23:t + 1].max() - low[t - 23:t + 1].min()) / close[t]),
            abs(close[t] / close[t - 24] - 1)]


def fit_qr(X, y, tau):
    n, p = X.shape
    # min tau*1'u + (1-tau)*1'v  s.t.  X b + u - v = y, u,v >= 0, b free
    c = np.concatenate([np.zeros(p), tau * np.ones(n), (1 - tau) * np.ones(n)])
    from scipy.sparse import hstack, identity, csr_matrix
    A = hstack([csr_matrix(X), identity(n), -identity(n)]).tocsr()
    bounds = [(None, None)] * p + [(0, None)] * (2 * n)
    res = linprog(c, A_eq=A, b_eq=y, bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError(res.message)
    return res.x[:p]


def boot_diff(days, a, b):
    uniq, inv = np.unique(days, return_inverse=True)
    n = np.bincount(inv).astype(float)
    ca, cb = np.bincount(inv, weights=a), np.bincount(inv, weights=b)
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, len(uniq), size=(DRAWS, len(uniq)))
    d = (ca[idx].sum(1) - cb[idx].sum(1)) / n[idx].sum(1)
    return [round(float(np.percentile(d, 2.5)) * 100, 2), round(float(np.percentile(d, 97.5)) * 100, 2)], int(len(uniq))


def pct(x):
    return round(float(x) * 100, 2)


def main():
    rows = json.loads((ROOT / "data" / "btc_1h.json").read_text())
    tm = np.array([r["time"] for r in rows])
    close = np.array([r["close"] for r in rows], float)
    high = np.array([r["high"] for r in rows], float)
    low = np.array([r["low"] for r in rows], float)
    idx = np.arange(LOOK, len(rows) - H)
    X = np.array([features(close, high, low, t) for t in idx])
    y = np.abs(close[idx + H] / close[idx] - 1)
    y_ex = np.array([max(high[t + 1:t + H + 1].max() / close[t] - 1, 1 - low[t + 1:t + H + 1].min() / close[t]) for t in idx])
    ntr = int(TRAIN_FRAC * len(idx))
    tr = np.arange(ntr)
    te = np.arange(ntr + EMBARGO, len(idx))
    beta = fit_qr(X[tr], y[tr], TAU)
    pred = np.maximum(0.0, X @ beta)
    mx = np.maximum(FIXED, pred)

    def block(sel):
        cov_l, cov_f, cov_m = (y[sel] <= pred[sel]), (y[sel] <= FIXED), (y[sel] <= mx[sel])
        return {"hours": int(len(sel)), "coverage_learned_pct": pct(cov_l.mean()), "coverage_fixed5_pct": pct(cov_f.mean()),
                "coverage_max5_learned_pct": pct(cov_m.mean()),
                "avg_width_learned_pct": pct(pred[sel].mean()), "avg_width_fixed_pct": 5.0,
                "avg_width_max5_learned_pct": pct(mx[sel].mean()),
                "median_width_learned_pct": pct(np.median(pred[sel])),
                "excursion_coverage_learned_pct": pct((y_ex[sel] <= pred[sel]).mean()),
                "excursion_coverage_fixed5_pct": pct((y_ex[sel] <= FIXED).mean()),
                "excursion_coverage_max5_learned_pct": pct((y_ex[sel] <= mx[sel]).mean())}

    test = block(te)
    train = block(tr)
    rv24 = X[:, 3]
    thr = np.percentile(rv24[te], 90)
    crash = te[rv24[te] >= thr]
    crash_b = block(crash)
    breach = te[y[te] > FIXED]
    days = (tm[idx[te]] // 86400)
    ci, nd = boot_diff(days, (y[te] <= pred[te]).astype(float), (y[te] <= FIXED).astype(float))
    ci_c, nd_c = boot_diff(tm[idx[crash]] // 86400, (y[crash] <= pred[crash]).astype(float), (y[crash] <= FIXED).astype(float))
    # episodes of fixed-shock breaches in test (contiguous hours)
    eps = []
    for t in breach:
        if eps and t == eps[-1][-1] + 1:
            eps[-1].append(t)
        else:
            eps.append([t])
    episodes = [{"from_utc": utc(tm[idx[e[0]]]), "to_utc": utc(tm[idx[e[-1]]]), "hours": len(e),
                 "max_abs_move_pct": pct(y[e].max()),
                 "learned_covered_hours": int((y[e] <= pred[e]).sum()),
                 "learned_shock_range_pct": [pct(pred[e].min()), pct(pred[e].max())]} for e in eps]
    c1 = bool(test["coverage_learned_pct"] >= test["coverage_fixed5_pct"] and test["avg_width_learned_pct"] < 5.0)
    c2 = bool(crash_b["coverage_learned_pct"] > crash_b["coverage_fixed5_pct"] and test["avg_width_learned_pct"] <= SIMILAR * 100)
    # weak spots: test hours where learned under-covers but fixed covers; and learned misses
    miss_l = te[y[te] > pred[te]]
    weak = {"learned_misses": int(len(miss_l)), "learned_misses_that_fixed_covers": int((y[miss_l] <= FIXED).sum()),
            "fixed_misses": int(len(breach)), "fixed_misses_that_learned_covers": int((y[breach] <= pred[breach]).sum()),
            "hours_learned_below_5pct": int((pred[te] < FIXED).sum()),
            "share_hours_learned_above_5pct": pct((pred[te] > FIXED).mean()),
            "worst_learned_miss": None}
    if len(miss_l):
        w = miss_l[np.argmax(y[miss_l] - pred[miss_l])]
        weak["worst_learned_miss"] = {"t_utc": utc(tm[idx[w]]), "move_pct": pct(y[w]), "learned_shock_pct": pct(pred[w])}
    # POST-HOC (not pre-registered, added after the result was seen): a fixed shock as wide on average as the learned
    # one, to separate "learned" from "simply wider".
    w = float(pred[te].mean())
    post_hoc = {"note": "not pre-registered; added after seeing results",
                "fixed_at_learned_avg_width_pct": pct(w),
                "test_coverage_fixed_at_that_width_pct": pct((y[te] <= w).mean()),
                "crash_coverage_fixed_at_that_width_pct": pct((y[crash] <= w).mean()),
                "test_coverage_fixed_5_5pct": pct((y[te] <= SIMILAR).mean()),
                "crash_coverage_fixed_5_5pct": pct((y[crash] <= SIMILAR).mean())}
    live_t = len(rows) - 1
    live = features(close, high, low, live_t)
    out = {
        "prereg": "research/audit2/adaptive_stress.md (committed before this run)",
        "data": {"file": "data/btc_1h.json", "bars": len(rows), "first_utc": utc(tm[0]), "last_utc": utc(tm[-1])},
        "tau": TAU, "horizon_h": H, "features": NAMES,
        "split": {"usable_hours": int(len(idx)), "train_hours": int(len(tr)),
                  "train_utc": [utc(tm[idx[tr[0]]]), utc(tm[idx[tr[-1]]])], "embargo_h": EMBARGO,
                  "test_hours": int(len(te)), "test_utc": [utc(tm[idx[te[0]]]), utc(tm[idx[te[-1]]])]},
        "coefficients": dict(zip(NAMES, [float(b) for b in beta])),
        "train_in_sample": train, "test": test,
        "test_coverage_diff_learned_minus_fixed_ci95_pct": ci, "test_days": nd,
        "crash_regime": {"definition": "test hours with rv_24h >= its test-period 90th percentile",
                         "rv24_threshold": float(thr), **crash_b,
                         "coverage_diff_ci95_pct": ci_c, "days": nd_c},
        "fixed_breach_episodes_in_test": episodes,
        "criteria": {"1_coverage_ge_fixed_and_width_lt_5": c1, "2_crash_coverage_gt_fixed_and_width_le_5.5": c2,
                     "verdict": "PASS" if (c1 or c2) else "FAIL"},
        "weak_spots": weak, "post_hoc": post_hoc,
        "last_bar": {"t_utc": utc(tm[live_t]), "learned_shock_pct": pct(max(0.0, float(np.dot(live, beta))))},
    }
    OUT.write_text(json.dumps(out, indent=1))
    MODEL.write_text(json.dumps({
        "what": "Linear quantile regression (tau=0.99) of |BTC close(t+24h)/close(t)-1| on features from hourly candles <= t",
        "fitted_on": "data/btc_1h.json train split " + " to ".join(out["split"]["train_utc"]),
        "prereg": "research/audit2/adaptive_stress.md", "evidence": "research/audit2/out/adaptive_stress.json",
        "tau": TAU, "horizon_h": H, "lookback_h": LOOK, "features": NAMES,
        "coefficients": [float(b) for b in beta], "verdict": out["criteria"]["verdict"]}, indent=1))
    print(json.dumps({k: out[k] for k in ("split", "coefficients", "test", "crash_regime", "criteria", "weak_spots",
                                          "test_coverage_diff_learned_minus_fixed_ci95_pct", "last_bar", "post_hoc")}, indent=1))
    print(json.dumps(episodes, indent=1))


if __name__ == "__main__":
    main()
