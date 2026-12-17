"""Trade Quality Engine (Sentinel v3): is the market paying this short-volatility trade enough for its risk?

PRE-REGISTRATION (written and committed before any evaluation window was run with this engine):
  * Volatility forecast. Ridge regression (alpha = 10, standardised features) predicting log realised volatility over
    the next H hours, H in {72, 168} (the horizon nearest the option's remaining life is used). Features at hour t,
    from hourly BTC log returns up to t only: log RV over 6 h, 24 h, 7 d, 30 d, and acceleration log(RV24h / RV7d).
    Trained ONLY on BTC hourly data whose target window ends before 17 Sep 2026 00:00 UTC (the study start).
    Baseline: EWMA variance, 72-hour half-life. The model used is chosen on a holdout inside the pre-study data
    (last 20% of pre-study samples, QLIKE loss), never on the study weeks. No implied volatility enters the forecast
    (no option history before the study); IV enters through the premium the seller receives.
  * P&L simulator. 10,000 block-bootstrap paths, 24-hour blocks, drawn from the trailing 180 days of hourly returns
    (demeaned), rescaled so their volatility equals the forecast. Each leg is repriced hourly with Black-Scholes at
    its entry implied volatility (held fixed: a stated simplification). Seller P&L includes the 1.5% entry cost, the
    v2 position-scaled trailing stop (10% of the $20k sleeve x size, measured from the trade's own peak) filled one
    hour later at +1.5% cost, and settlement at expiry.
  * Decision. SKIP if the data are unreliable (no mark, IV not solvable, < 24 h to expiry, < 30 days of history) or
    the expected P&L after costs is <= 0. Otherwise APPROVE, and the v2 joint-stress gate may then REDUCE the size.
    The threshold is break-even: no parameter was fitted to returns.
"""
import json
import math
import time
from pathlib import Path

import numpy as np
from scipy.optimize import brentq
from scipy.special import ndtr

HERE = Path(__file__).parent
HOUR, YEAR_H = 3600, 8760
CUTOFF = 1789603200                       # 2026-09-17 00:00 UTC
HORIZONS = (72, 168)
ALPHA = 10.0
N_PATHS, BLOCK, POOL_DAYS = 10_000, 24, 180
COST, SLEEVE, STOP = 0.015, 20_000.0, 0.10
FEATURES = ["log RV 6h", "log RV 24h", "log RV 7d", "log RV 30d", "log RV24h/RV7d"]


def _rv(r2_cum, i, n):
    return math.sqrt(max(r2_cum[i + 1] - r2_cum[i + 1 - n], 1e-12) * YEAR_H / n)


def features(r2_cum, i):
    """i indexes the hourly return series; uses returns 0..i only."""
    v = [_rv(r2_cum, i, n) for n in (6, 24, 168, 720)]
    return [math.log(x) for x in v] + [math.log(v[1] / v[2])]


def target(r2_cum, i, h):
    return math.log(math.sqrt(max(r2_cum[i + 1 + h] - r2_cum[i + 1], 1e-12) * YEAR_H / h))


def ewma_ann_vol(r, i, half_life=72):
    lam = 0.5 ** (1 / half_life)
    w = lam ** np.arange(min(i + 1, 24 * 60))[::-1]
    seg = r[i + 1 - len(w): i + 1]
    return math.sqrt(float((w * seg ** 2).sum() / w.sum()) * YEAR_H)


def _ridge(X, y):
    mu, sd = X.mean(0), X.std(0) + 1e-12
    Z = (X - mu) / sd
    A = Z.T @ Z + ALPHA * np.eye(Z.shape[1])
    w = np.linalg.solve(A, Z.T @ (y - y.mean()))
    resid = y - (Z @ w + y.mean())
    return {"mu": mu.tolist(), "sd": sd.tolist(), "w": w.tolist(), "b": float(y.mean()), "resid_var": float(resid.var())}


def _pred(m, f):
    return float(((np.array(f) - m["mu"]) / m["sd"]) @ m["w"] + m["b"])


def qlike(var_hat, var_true):
    x = var_true / var_hat
    return float(np.mean(x - np.log(x) - 1))


def fit_models():
    """Fit on pre-study BTC hourly data only and pick ridge vs EWMA on a pre-study holdout. Writes data/tqe_model.json."""
    rows = json.loads((HERE / "data" / "btc_1h.json").read_text())
    t = np.array([int(x["time"]) + HOUR for x in rows]); c = np.array([float(x["close"]) for x in rows])
    r = np.diff(np.log(c)); tr = t[1:]
    r2 = np.concatenate([[0.0], np.cumsum(r ** 2)])
    out = {"fitted_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "cutoff_utc": "2026-09-17T00:00:00Z",
           "features": FEATURES, "alpha": ALPHA, "models": {}, "selection": {}}
    for h in HORIZONS:
        idx = [i for i in range(720, len(r) - h, 6) if tr[i + h] < CUTOFF]
        X = np.array([features(r2, i) for i in idx]); y = np.array([target(r2, i, h) for i in idx])
        cut = int(len(idx) * 0.8)
        m80 = _ridge(X[:cut], y[:cut])
        var_true = np.exp(2 * y[cut:])
        var_ridge = np.array([math.exp(2 * _pred(m80, f) + 2 * m80["resid_var"]) for f in X[cut:]])
        var_ewma = np.array([ewma_ann_vol(r, i) ** 2 for i in idx[cut:]])
        q = {"ridge": qlike(var_ridge, var_true), "ewma_72h": qlike(var_ewma, var_true)}
        out["selection"][str(h)] = {"holdout_qlike": {k: round(v, 4) for k, v in q.items()}, "n_train": cut,
                                    "n_holdout": len(idx) - cut, "picked": min(q, key=q.get)}
        out["models"][str(h)] = _ridge(X, y)
    (HERE / "data" / "tqe_model.json").write_text(json.dumps(out, indent=1))
    return out


class Engine:
    def __init__(self, und):
        """und: {bar_close_unix: BTC mark close}, the same series the study replays."""
        self.cfg = json.loads((HERE / "data" / "tqe_model.json").read_text())
        self.t = np.array(sorted(und)); c = np.array([und[x] for x in self.t])
        self.r = np.diff(np.log(c)); self.r2 = np.concatenate([[0.0], np.cumsum(self.r ** 2)])
        self.pos = {int(x): k - 1 for k, x in enumerate(self.t)}   # time -> index of the return ending at that bar
        self.cache = {}

    def forecast(self, t, hours):
        h = min(HORIZONS, key=lambda x: abs(x - hours))
        i = self.pos[int(t)]
        if self.cfg["selection"][str(h)]["picked"] == "ewma_72h":
            return ewma_ann_vol(self.r, i), "ewma_72h", h
        m = self.cfg["models"][str(h)]
        return math.exp(_pred(m, features(self.r2, i)) + m["resid_var"]), "ridge", h

    def assess(self, t, S, legs, settle, size=1.0, seed=0):
        """legs: [(kind 'C'/'P', strike, mark)]. Returns the decision record (cached per t and legs)."""
        key = (int(t), tuple(legs), int(settle), size)
        if key in self.cache:
            return self.cache[key]
        hours = int((settle - t) // HOUR)
        i = self.pos.get(int(t))
        rec = {"t": int(t), "hours_to_expiry": hours}
        why = None
        if i is None or i < 720 or i < 24 * 30:
            why = "less than 30 days of history"
        elif hours < 24:
            why = "under 24 h to expiry"
        ivs = []
        if not why:
            for kind, K, m in legs:
                iv = _iv(m, S, K, hours / YEAR_H, kind)
                if iv is None:
                    why = f"implied volatility not solvable for {kind} {K:.0f}"
                    break
                ivs.append(iv)
        if why:
            rec.update(decision="SKIP", reason=f"unreliable data: {why}")
            self.cache[key] = rec
            return rec
        vol, model, h = self.forecast(t, hours)
        pool = self.r[max(0, i + 1 - POOL_DAYS * 24): i + 1]
        pool = pool - pool.mean()
        scale = (vol / math.sqrt(YEAR_H)) / pool.std()
        rng = np.random.default_rng(seed + int(t) % 100_000)
        nb = -(-hours // BLOCK)
        starts = rng.integers(0, len(pool) - BLOCK, size=(N_PATHS, nb))
        steps = pool[starts[..., None] + np.arange(BLOCK)].reshape(N_PATHS, nb * BLOCK)[:, :hours] * scale
        Sp = S * np.exp(np.cumsum(steps, 1))                         # hours 1..hours
        T = (hours - np.arange(1, hours + 1)) / YEAR_H
        val = np.zeros_like(Sp)
        for (kind, K, _), iv in zip(legs, ivs):
            val += _bs_vec(Sp, K, T, iv, kind)
        prem = sum(m for _, _, m in legs)
        eq0 = SLEEVE - size * prem * COST                               # cash after the sale minus marked liability
        eq = SLEEVE + size * prem * (1 - COST) - size * val
        peak = np.maximum.accumulate(np.concatenate([np.full((N_PATHS, 1), eq0), eq], 1), 1)[:, 1:]
        hit = eq < peak - STOP * peak * size
        hit[:, -1] = False                                           # expiry settles instead
        first = np.where(hit.any(1), hit.argmax(1), -1)
        final = eq[:, -1].copy()                                     # settlement (T=0 gives intrinsic)
        st = first >= 0
        exit_h = np.minimum(first[st] + 1, hours - 1)
        final[st] = SLEEVE + size * prem * (1 - COST) - size * val[st, exit_h] * (1 + COST)
        pnl = final - SLEEVE
        es5 = float(np.sort(pnl)[: N_PATHS // 20].mean())
        rec.update(decision="APPROVE" if pnl.mean() > 0 else "SKIP", expected_pnl=round(float(pnl.mean()), 2),
                   p_loss=round(float((pnl < 0).mean()), 3), es5=round(es5, 2), stop_prob=round(float(st.mean()), 3),
                   premium=round(size * prem, 2), entry_cost=round(size * prem * COST, 2),
                   forecast_vol=round(vol, 4), implied_vol=round(float(np.mean(ivs)), 4), model=model, horizon=h)
        if rec["decision"] == "SKIP":
            rec["reason"] = (f"expected P&L ${pnl.mean():,.0f} after costs: premium ${size * prem:,.0f} at IV "
                             f"{np.mean(ivs):.0%} vs forecast vol {vol:.0%}")
        else:
            rec["reason"] = (f"expected P&L +${pnl.mean():,.0f} after costs: IV {np.mean(ivs):.0%} vs forecast "
                             f"vol {vol:.0%}; loss probability {(pnl < 0).mean():.0%}")
        self.cache[key] = rec
        return rec


def _bs_vec(S, K, T, v, kind):
    T = np.maximum(T, 1e-9)
    sq = v * np.sqrt(T)
    d1 = (np.log(S / K) + 0.5 * v * v * T) / sq; d2 = d1 - sq
    p = S * ndtr(d1) - K * ndtr(d2) if kind == "C" else K * ndtr(-d2) - S * ndtr(-d1)
    intrinsic = np.maximum(S - K, 0) if kind == "C" else np.maximum(K - S, 0)
    return np.where(T <= 1e-8, intrinsic, p)


def _iv(price, S, K, T, kind):
    intrinsic = max(0.0, S - K) if kind == "C" else max(0.0, K - S)
    if T <= 0 or price <= intrinsic + 1e-6:
        return None
    f = lambda v: float(_bs_vec(np.array(S), K, np.array(T), v, kind)) - price
    try:
        return brentq(f, 0.01, 6.0)
    except ValueError:
        return None


if __name__ == "__main__":
    print(json.dumps(fit_models()["selection"], indent=1))
