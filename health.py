"""Calibrated market-health score + a separate stress-budget gauge.

Market health answers "is the market outside the conditions this strategy normally trades in?".
Features at each completed hourly bar (data available at that instant only):
  vol_ratio   log(EWMA vol, half-life 6 h / EWMA vol, half-life 72 h)
  shock       |hourly log return| / previous slow (72 h) hourly vol
  changepoint BOCPD posterior mass on run length <= 3 h, on standardised log |returns|
Each feature becomes a percentile of its own FIT-block history; the bar's badness is the max over features;
that badness is ranked against a separate CALIBRATION block, and the rank p maps to health piecewise:
(0,100) (.95,70) (.99,40) (1,0). So health 70 = a top-5% bar, 40 = a top-1% bar, by construction, with
the alert budget fixed before the replayed event. The score is relative stress, not a probability of loss.
"""
import math

import numpy as np
from scipy.stats import t as student

HL_FAST, HL_SLOW = 6, 72


def ewma_vol(r, hl):
    lam = math.exp(-math.log(2) / hl)
    v, out = None, []
    for x in r:
        v = x * x if v is None else lam * v + (1 - lam) * x * x
        out.append(math.sqrt(v))
    return np.array(out)


class BOCPD:
    """Adams & MacKay 2007; Normal-Inverse-Gamma prior mu=0, kappa=.5, alpha=3, beta=2; hazard 1/168; run <= 336 h."""

    def __init__(self, hazard=1 / 168, max_run=336):
        self.h, self.max_run = hazard, max_run
        self.prior = (0.0, 0.5, 3.0, 2.0)
        self.logR = np.array([0.0])
        self.mu, self.k, self.a, self.b = (np.array([v]) for v in self.prior)

    def update(self, x):
        scale = np.sqrt(self.b * (self.k + 1) / (self.a * self.k))
        logp = student.logpdf(x, 2 * self.a, loc=self.mu, scale=scale)
        grow = self.logR + logp + math.log(1 - self.h)
        cp = np.logaddexp.reduce(self.logR + logp + math.log(self.h))
        logR = np.append(cp, grow)
        logR -= np.logaddexp.reduce(logR)
        m0, k0, a0, b0 = self.prior
        mu = np.append(m0, (self.k * self.mu + x) / (self.k + 1)); k = np.append(k0, self.k + 1)
        a = np.append(a0, self.a + 0.5); b = np.append(b0, self.b + self.k * (x - self.mu) ** 2 / (2 * (self.k + 1)))
        n = min(len(logR), self.max_run)
        self.logR, self.mu, self.k, self.a, self.b = logR[:n], mu[:n], k[:n], a[:n], b[:n]
        self.logR -= np.logaddexp.reduce(self.logR)
        return float(np.exp(self.logR[:4]).sum())


def features(closes):
    """closes: array of hourly underlying marks. Returns dict of feature arrays aligned to closes (no look-ahead)."""
    r = np.diff(np.log(closes), prepend=np.log(closes[0]))
    fast, slow = ewma_vol(r, HL_FAST), ewma_vol(r, HL_SLOW)
    prev_slow = np.concatenate([[slow[0]], slow[:-1]])
    vol_ratio = np.log(np.maximum(fast, 1e-9) / np.maximum(slow, 1e-9))
    shock = np.abs(r) / np.maximum(prev_slow, 1e-9)
    la = np.log(np.abs(r) + 1e-6)
    return {"r": r, "vol_ratio": vol_ratio, "shock": shock, "log_abs": la, "fast": fast, "slow": slow}


class MarketHealth:
    FEATS = ("vol_ratio", "shock", "changepoint")

    def __init__(self, closes, fit, calib, warm=200):
        """fit, calib: index slices (before the evaluated window)."""
        self.f = features(closes)
        la = self.f["log_abs"]
        med = np.median(la[fit]); mad = 1.4826 * np.median(np.abs(la[fit] - med))
        z = (la - med) / max(mad, 1e-6)
        bo = BOCPD()
        cp = np.zeros(len(z))
        for i, x in enumerate(z):
            cp[i] = bo.update(float(x))
        cp[:warm] = 0.0                                      # cold start suppressed
        self.f["changepoint"] = cp
        self.ref = {k: np.sort(self.f[k][fit]) for k in self.FEATS}
        bad = self.badness_all()
        self.calib = np.sort(bad[calib])

    def pct(self, k, x):
        ref = self.ref[k]
        lo, hi = np.searchsorted(ref, x, "left"), np.searchsorted(ref, x, "right")
        return (lo + hi) / 2 / len(ref)                      # mid-rank

    def badness_all(self):
        n = len(self.f["r"])
        return np.array([max(self.pct(k, self.f[k][i]) for k in self.FEATS) for i in range(n)])

    def at(self, i):
        per = {k: self.pct(k, self.f[k][i]) for k in self.FEATS}
        b = max(per.values())
        c = self.calib
        p = (np.searchsorted(c, b, "left") + np.searchsorted(c, b, "right")) / 2 / len(c)
        h = float(np.interp(p, [0, .95, .99, 1.0], [100, 70, 40, 0]))
        top = max(per, key=per.get)
        return {"health": round(h, 1), "p": round(float(p), 4), "top": top,
                "parts": {k: round(v, 3) for k, v in per.items()}}
