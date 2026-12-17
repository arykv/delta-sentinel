"""Delta Sentinel engine: a health score and guardrail actions for a running options strategy.

Four detectors, each 0-100 (100 = healthy), combined into one score:
  regime     live realised vol vs the strategy's own backtest fingerprint + Bayesian change-point
  execution  live slippage vs the strategy's normal slippage
  exposure   loss from a 1-sigma daily move on the account's net greeks, as a share of equity
  margin     equity left over maintenance margin after a stress (spot -4%, IV +10 vol points)
Rules, not the LLM, decide actions; the narrator only explains the numbers.
"""
import math
from dataclasses import dataclass, field

import numpy as np
from scipy.stats import norm

HOURS_PER_YEAR = 24 * 365


# ---------------------------------------------------------------- pricing (Black-Scholes, r = 0)
def bs(S, K, T, vol, kind):
    T = max(T, 1e-6); vol = max(vol, 1e-4)
    d1 = (math.log(S / K) + 0.5 * vol * vol * T) / (vol * math.sqrt(T)); d2 = d1 - vol * math.sqrt(T)
    if kind == "C":
        price, delta = S * norm.cdf(d1) - K * norm.cdf(d2), norm.cdf(d1)
    else:
        price, delta = K * norm.cdf(-d2) - S * norm.cdf(-d1), norm.cdf(d1) - 1
    gamma = norm.pdf(d1) / (S * vol * math.sqrt(T))
    vega = S * norm.pdf(d1) * math.sqrt(T) / 100            # per vol point
    return price, delta, gamma, vega


@dataclass
class Leg:
    kind: str        # "C" or "P"
    strike: float
    expiry_h: float  # absolute hour index of expiry
    qty: float       # BTC, negative = short
    entry: float     # premium per BTC at entry

    def value(self, S, t, vol):
        return bs(S, self.strike, (self.expiry_h - t) / HOURS_PER_YEAR, vol, self.kind)


def book_greeks(legs, S, t, vol):
    v = d = g = ve = 0.0
    for L in legs:
        p, dl, gm, vg = L.value(S, t, vol)
        v += L.qty * p; d += L.qty * dl; g += L.qty * gm; ve += L.qty * vg
    return v, d, g, ve


def margin_required(legs, S):
    """Exchange-style short-option margin (simplified): 10% of spot per short BTC, 5% floor on longs ignored."""
    im = sum(abs(L.qty) * 0.10 * S for L in legs if L.qty < 0)
    return im, 0.5 * im                                       # initial, maintenance


# ---------------------------------------------------------------- Bayesian online change-point (Adams & MacKay 2007)
class BOCPD:
    """Normal-Gamma conjugate model on hourly log-returns; returns P(change in the last few hours)."""

    def __init__(self, hazard=1 / 240, mu0=0.0, kappa0=1.0, alpha0=1.0, beta0=1e-5):
        self.h = hazard
        self.R = np.array([1.0])
        self.mu = np.array([mu0]); self.kappa = np.array([kappa0])
        self.alpha = np.array([alpha0]); self.beta = np.array([beta0])
        self.prior = (mu0, kappa0, alpha0, beta0)

    def update(self, x):
        mu, k, a, b = self.mu, self.kappa, self.alpha, self.beta
        scale = np.sqrt(b * (k + 1) / (a * k))
        from scipy.stats import t as student
        pred = student.pdf(x, 2 * a, loc=mu, scale=scale)
        growth = self.R * pred * (1 - self.h)
        cp = (self.R * pred * self.h).sum()
        R = np.append(cp, growth); R /= R.sum()
        mu0, k0, a0, b0 = self.prior
        nmu = np.append(mu0, (k * mu + x) / (k + 1)); nk = np.append(k0, k + 1)
        na = np.append(a0, a + 0.5); nb = np.append(b0, b + k * (x - mu) ** 2 / (2 * (k + 1)))
        keep = min(len(R), 600)                                # truncate run-length for speed
        self.R, self.mu, self.kappa, self.alpha, self.beta = R[:keep], nmu[:keep], nk[:keep], na[:keep], nb[:keep]
        self.R /= self.R.sum()
        return float(self.R[:6].sum())                         # mass on "the regime started < 6 h ago"


# ---------------------------------------------------------------- the score
@dataclass
class Guardrails:
    watch: float = 70          # below: Watch
    critical: float = 40       # below: Critical
    watch_action: str = "halve size, hold new webhook entries"
    critical_action: str = "flatten and pause"
    resume_after_h: int = 12   # consecutive healthy hours before the bot may trade again


@dataclass
class Fingerprint:
    """What 'normal' looked like in the strategy's backtest / history window."""
    vol_samples: np.ndarray            # annualised 24h realised vols seen in backtest
    slip_median: float                 # typical slippage, share of premium
    hours: int = 0


def clip(x):
    return float(max(0.0, min(100.0, x)))


@dataclass
class Health:
    score: float
    parts: dict
    status: str
    reasons: list = field(default_factory=list)


def assess(fp: Fingerprint, rv24, cp_prob, slip, legs, S, t, vol, equity):
    pct = float((fp.vol_samples < rv24).mean())                       # where today sits in the backtest
    regime = clip(100 - 160 * max(0.0, pct - 0.6) - 55 * cp_prob)
    slip_ratio = slip / max(fp.slip_median, 1e-9)
    execution = clip(100 - 28 * max(0.0, slip_ratio - 1.2))
    if legs:
        _, d, g, ve = book_greeks(legs, S, t, vol)
        move = S * vol / math.sqrt(365)                                # 1-sigma daily move
        loss = abs(d * move) - 0.5 * g * move * move                   # short gamma makes this worse
        loss = max(loss, -0.5 * g * move * move + abs(d) * move)
        exposure = clip(100 - 400 * loss / max(equity, 1))
        S2, v2 = S * 0.96, vol + 0.10
        val_now = book_greeks(legs, S, t, vol)[0]; val_st = book_greeks(legs, S2, t, v2)[0]
        stressed = equity + (val_st - val_now)
        _, mm = margin_required(legs, S2)
        cushion = (stressed - mm) / max(equity, 1)
        margin = clip(cushion * 160)
    else:
        exposure = margin = 100.0; pct_loss = 0
    parts = {"regime": regime, "execution": execution, "exposure": exposure, "margin": margin}
    worst = min(parts.values())
    score = round(0.45 * worst + 0.55 * (0.3 * regime + 0.2 * execution + 0.2 * exposure + 0.3 * margin), 1)
    reasons = []
    if regime < 70:
        reasons.append(f"realised vol {rv24:.0%} is above {pct:.0%} of the backtest hours"
                       + (f"; change-point probability {cp_prob:.0%}" if cp_prob > 0.2 else ""))
    if execution < 70:
        reasons.append(f"slippage is {slip_ratio:.1f}x the strategy's normal")
    if legs and exposure < 70:
        reasons.append("a one-sigma day on current greeks would cost a large share of equity")
    if legs and margin < 70:
        reasons.append(f"after a -4% / +10 vol shock only {max(cushion, 0):.0%} of equity would sit above maintenance margin")
    status = "healthy" if score >= 70 else ("watch" if score >= 40 else "critical")
    return Health(score, {k: round(v, 1) for k, v in parts.items()}, status, reasons)


def narrate(h: Health, action: str, extra: str = "") -> str:
    """Plain-language explanation grounded only in engine numbers (deterministic template; an LLM can
    rephrase this text but never decides)."""
    if h.status == "healthy" and not action:
        return f"Health {h.score:.0f}/100. Running as tested."
    why = "; ".join(h.reasons) or "conditions moved outside the tested range"
    s = f"Health {h.score:.0f}/100 ({h.status}). {why[0].upper() + why[1:]}."
    if action:
        s += f" Action under your guardrail: {action}."
    return s + (" " + extra if extra else "")
