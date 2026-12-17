"""Tasks 3 + 4: recompute the TQE forecast-loss numbers and the training/holdout dates, read-only.
* Holdout QLIKE (0.3962 / 0.6819 at 72 h; 0.3251 / 0.7160 at 168 h): the selection arithmetic of tqe.fit_models(),
  re-executed here with tqe.py's own functions on data/btc_1h.json. tqe.fit_models() itself is NOT called (it writes
  data/tqe_model.json). The full-sample refit is also recomputed and compared with the frozen data/tqe_model.json.
* In-study QLIKE (0.235 vs 0.291): study_v3.forecast_check() arithmetic re-executed on the tqe_log records saved in
  data/study_v3.json (crash window excluded, as study_v3.main did), against the cached MARK:BTCUSD series.
* Dates of every training / holdout sample, target overlap, and the U1/U2 relation (PREREG_UNSEEN.md).
    .venv/bin/python research/audit2/forecast_check.py      # writes research/audit2/out/forecast_check.json
"""
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

import tqe  # noqa: E402  (functions only; fit_models() is never called)

U = lambda t: time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(t)))
HOUR = 3600


def holdout():
    rows = json.loads((lib.ROOT / "data" / "btc_1h.json").read_text())
    t = np.array([int(x["time"]) + HOUR for x in rows]); c = np.array([float(x["close"]) for x in rows])
    r = np.diff(np.log(c)); tr = t[1:]
    r2 = np.concatenate([[0.0], np.cumsum(r ** 2)])
    frozen = json.loads((lib.ROOT / "data" / "tqe_model.json").read_text())
    out = {"btc_1h": {"bars": len(rows), "first_bar_open_utc": U(rows[0]["time"]), "last_bar_open_utc": U(rows[-1]["time"])}}
    for h in tqe.HORIZONS:
        idx = [i for i in range(720, len(r) - h, 6) if tr[i + h] < tqe.CUTOFF]
        X = np.array([tqe.features(r2, i) for i in idx]); y = np.array([tqe.target(r2, i, h) for i in idx])
        cut = int(len(idx) * 0.8)
        m80 = tqe._ridge(X[:cut], y[:cut])
        var_true = np.exp(2 * y[cut:])
        var_ridge = np.array([math.exp(2 * tqe._pred(m80, f) + 2 * m80["resid_var"]) for f in X[cut:]])
        var_ewma = np.array([tqe.ewma_ann_vol(r, i) ** 2 for i in idx[cut:]])
        q_r, q_e = tqe.qlike(var_ridge, var_true), tqe.qlike(var_ewma, var_true)
        full = tqe._ridge(X, y); fm = frozen["models"][str(h)]
        refit_diff = max(max(abs(a - b) for a, b in zip(full[k], fm[k])) for k in ("mu", "sd", "w"))
        refit_diff = max(refit_diff, abs(full["b"] - fm["b"]), abs(full["resid_var"] - fm["resid_var"]))
        # sample i: features use returns ending at tr[i]; target = returns over (tr[i], tr[i+h]]
        tf = lambda i: int(tr[i]); te = lambda i: int(tr[i + h])
        tr_i, ho_i = idx[:cut], idx[cut:]
        # per-observation loss differential, blocked by calendar week, for a rough CI (overlap-aware)
        xr = var_true / var_ridge; xe = var_true / var_ewma
        d = (xe - np.log(xe) - 1) - (xr - np.log(xr) - 1)
        wk = np.array([(tf(i) - tf(ho_i[0])) // (7 * 86400) for i in ho_i])
        blocks = [d[wk == w] for w in np.unique(wk)]
        rng = np.random.default_rng(0)
        bs = [np.concatenate([blocks[j] for j in rng.integers(0, len(blocks), len(blocks))]).mean() for _ in range(2000)]
        out[str(h)] = {
            "horizon_h": h, "stride_h": 6, "n_total": len(idx), "n_train": cut, "n_holdout": len(idx) - cut,
            "frozen_selection": frozen["selection"][str(h)],
            "recomputed_qlike_ridge": q_r, "recomputed_qlike_ewma_72h": q_e,
            "relative_reduction_pct": (1 - q_r / q_e) * 100,
            "relative_reduction_from_rounded_pct": (1 - frozen["selection"][str(h)]["holdout_qlike"]["ridge"]
                                                    / frozen["selection"][str(h)]["holdout_qlike"]["ewma_72h"]) * 100,
            "train_feature_time_utc": [U(tf(tr_i[0])), U(tf(tr_i[-1]))],
            "train_target_window_utc": [U(tf(tr_i[0])), U(te(tr_i[-1]))],
            "holdout_feature_time_utc": [U(tf(ho_i[0])), U(tf(ho_i[-1]))],
            "holdout_target_window_utc": [U(tf(ho_i[0])), U(te(ho_i[-1]))],
            "earliest_return_used_utc": U(int(tr[tr_i[0] - 719]) - HOUR),
            "train_targets_overlapping_holdout_targets": int(sum(1 for i in tr_i if te(i) > tf(ho_i[0]))),
            "gap_between_last_train_target_end_and_first_holdout_feature_h": (tf(ho_i[0]) - te(tr_i[-1])) / HOUR,
            "each_target_overlaps_next_n_samples": h // 6 - 1,
            "holdout_calendar_weeks": len(blocks),
            "holdout_loss_diff_ewma_minus_ridge_mean": float(d.mean()),
            "holdout_loss_diff_weekblock_bootstrap_95ci": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))],
            "refit_all_vs_frozen_tqe_model_max_abs_diff": refit_diff,
        }
    return out


def in_study():
    from fixed_run import market
    mk = market()
    S = json.loads((lib.ROOT / "data" / "study_v3.json").read_text())
    logs = []
    for w in S["windows"]:
        if w["window"].startswith("crash"):
            continue
        logs += w["E_v3_tqe"]["tqe_log"]
    t_sorted = np.array(sorted(mk.und)); c = np.array([mk.und[x] for x in t_sorted])
    r = np.diff(np.log(c)); pos = {int(x): k - 1 for k, x in enumerate(t_sorted)}
    rec = []
    for q in logs:
        if "forecast_vol" not in q:
            continue
        i, h = pos[q["t"]], q["hours_to_expiry"]
        if i + h >= len(r):
            continue
        rv = math.sqrt(float((r[i + 1:i + 1 + h] ** 2).sum()) * 8760 / h)
        rec.append((q["t"], h, q.get("bot"), q.get("model"), q.get("horizon"), q["forecast_vol"], q["implied_vol"], rv))
    t, h, _, model, hz, f, iv, rv = zip(*rec)
    f, iv, rv = map(np.array, (f, iv, rv))
    L = lambda hat: rv ** 2 / hat ** 2 - np.log(rv ** 2 / hat ** 2) - 1
    lf, li = L(f), L(iv)
    wk = np.array([(x - min(t)) // (7 * 86400) for x in t])
    blocks = [(li - lf)[wk == w] for w in np.unique(wk)]
    rng = np.random.default_rng(0)
    bs = [np.concatenate([blocks[j] for j in rng.integers(0, len(blocks), len(blocks))]).mean() for _ in range(2000)]
    ends = sorted(zip(t, h))
    overl = sum(1 for a in range(len(ends)) for b in range(a + 1, len(ends)) if ends[b][0] < ends[a][0] + ends[a][1] * HOUR)
    return {"n": len(rec), "frozen_forecast_check": S["forecast_check"],
            "assessed_logs_excl_crash": len(logs), "with_forecast": sum("forecast_vol" in q for q in logs),
            "qlike_forecast": float(lf.mean()), "qlike_implied": float(li.mean()),
            "relative_reduction_pct": (1 - lf.mean() / li.mean()) * 100,
            "decision_times_utc": [U(min(t)), U(max(t))], "distinct_decision_days": len(set(x // 86400 for x in t)),
            "horizons_h": sorted(set(h)), "models_used": sorted(set(model)), "forecast_horizon_buckets": sorted(set(hz)),
            "pairs_with_overlapping_realised_windows": overl, "pairs_total": len(rec) * (len(rec) - 1) // 2,
            "calendar_weeks": len(blocks), "loss_diff_implied_minus_forecast_mean": float((li - lf).mean()),
            "loss_diff_weekblock_bootstrap_95ci": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))],
            "share_obs_forecast_better": float((lf < li).mean())}


def main():
    out = {"doc": __doc__, "cutoff_utc": U(tqe.CUTOFF), "holdout": holdout(), "in_study": in_study()}
    (lib.OUT / "forecast_check.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out["holdout"], indent=1)); print(json.dumps(out["in_study"], indent=1))


if __name__ == "__main__":
    main()
