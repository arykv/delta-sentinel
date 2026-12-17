"""Cohort model for the Case for Delta tab: does protecting traders keep enough of them trading to pay back the fees
Sentinel gives up?

What is measured and what is assumed
------------------------------------
MEASURED (research/audit2/out/admission_flow.json, the 12-week order-flow study, 17 Sep - 10 Dec 2026):
  * each rule's hourly account equity path on one $40,000 account with the same two option-selling bots
    (P1 per-bot check = today, P2 hard account limit, P3 Sentinel size-down, P4 Sentinel + hourly reduce-only fixes;
    P4 was designed after P1-P3 were seen and is labelled post hoc);
  * each rule's Delta fees over the window.
ASSUMED (every one is an input on screen):
  * a trader stops trading for good when the account falls `quit_drawdown` below its peak (default 50%, the
    assumption another finalist uses; we show the whole range);
  * a trader also leaves for unrelated reasons at `base_churn` a month, the same for every rule;
  * future markets look like these 12 weeks: we resample whole 7-day blocks of the measured daily returns (block
    bootstrap). These weeks lost money under every rule, so this is a harsh market, not a neutral one. The "flat"
    market removes each rule's average daily drift (same swings, zero trend) to show the case where few traders hit
    the quit line, which is where Sentinel's lower fee rate costs Delta;
  * fees scale with the account: a trader at 60% of the starting equity pays 60% of the window's fee rate.
Common random numbers: every rule sees the same resampled weeks and the same unrelated-churn draws, so the
comparison is between rules, not between luck. Seeded, so the same inputs always give the same answer.

Retention is not measured anywhere in this prototype. This model turns the measured drawdowns into fees under a
stated quit rule; the 90-day pilot is what would measure it.
"""
import json
import math
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
STUDY = HERE / "research/audit2/out/admission_flow.json"
POLICIES = [("P1", "Per-bot check (today)"), ("P2", "Hard account limit"), ("P3", "Sentinel, entry only"),
            ("P4", "Sentinel + hourly fixes (post hoc)")]
_CACHE = {}


class Invalid(ValueError):
    pass


def _num(x, name, lo, hi):
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise Invalid(f"{name} must be a number")
    if not math.isfinite(v) or v < lo or v > hi:
        raise Invalid(f"{name} must be between {lo:g} and {hi:g}")
    return v


def _load():
    """Daily returns and daily fee rate per rule, from the measured hourly paths."""
    if "d" in _CACHE:
        return _CACHE["d"]
    d = json.loads(STUDY.read_text())
    p4 = d["post_hoc"]["P4_continuous_supervision"]
    paths = dict(d["paths"], P4=p4["path"])
    fees = {k: d["variants"][k]["delta_fees_usd"] for k in ("P1", "P2", "P3")}
    fees["P4"] = p4["metrics"]["delta_fees_usd"]
    acct = float(d["account_usd"])
    out = {}
    for k, _ in POLICIES:
        eq = np.asarray(paths[k]["equity"], float)
        daily = eq[::24]                                   # hourly path -> one mark a day (same hour each day)
        n_days = len(daily) - 1
        r = daily[1:] / daily[:-1] - 1.0
        out[k] = {"r": r, "fee_per_day": fees[k] / n_days, "fees_window": fees[k], "n_days": n_days,
                  "final_equity": float(eq[-1]), "max_dd_pct": float(100 * (1 - eq / np.maximum.accumulate(eq)).max())}
    _CACHE["d"] = (out, acct, d.get("data_span_utc", {}))
    return _CACHE["d"]


def _simulate(r_by_pol, blocks, churn_day, quit_dd, fee_day, acct, horizon):
    """One rule over every simulated trader: returns months active, lifetime fees and final equity per trader."""
    n, n_blocks = blocks.shape
    eq = np.full(n, acct)
    peak = eq.copy()
    alive = np.ones(n, bool)
    days_active = np.zeros(n)
    fees = np.zeros(n)
    day = 0
    for b in range(n_blocks):
        for j in range(7):
            if day >= horizon:
                break
            idx = blocks[:, b] * 7 + j                      # same calendar block for every rule (common numbers)
            rr = r_by_pol[np.minimum(idx, len(r_by_pol) - 1)]
            fees += np.where(alive, fee_day * eq / acct, 0.0)
            days_active += alive
            eq = np.where(alive, eq * (1 + rr), eq)
            peak = np.maximum(peak, eq)
            quit_now = alive & ((eq <= peak * (1 - quit_dd)) | churn_day[:, day])
            alive &= ~quit_now
            day += 1
    return days_active / 30.4375, fees, eq, alive


def cohort(quit_drawdown="50", base_churn="3", horizon_months="24", traders="1000", seed="17", market="measured"):
    if market not in ("measured", "flat"):
        raise Invalid("market must be measured or flat")
    q = _num(quit_drawdown, "quit after a drawdown of (%)", 5, 95) / 100
    c = _num(base_churn, "unrelated churn per month (%)", 0, 50) / 100
    h_m = _num(horizon_months, "horizon (months)", 1, 60)
    n_out = int(_num(traders, "traders", 1, 1e8))
    s = int(_num(seed, "seed", 0, 1e9))
    data, acct, span = _load()
    n_days_data = min(v["n_days"] for v in data.values())
    n_blk_data = n_days_data // 7                          # whole 7-day blocks in the measured window (12)
    horizon = int(round(h_m * 30.4375))
    n_sim = 4000
    rng = np.random.default_rng(s)
    blocks = rng.integers(0, n_blk_data, size=(n_sim, math.ceil(horizon / 7)))
    p_day = 1 - (1 - c) ** (1 / 30.4375)
    churn_day = rng.random((n_sim, horizon)) < p_day
    rows = []
    for k, label in POLICIES:
        v = data[k]
        r_use = v["r"] - v["r"].mean() if market == "flat" else v["r"]   # flat: same day-to-day swings, zero drift
        months, fees, eq, alive = _simulate(r_use, blocks, churn_day, q, v["fee_per_day"], acct, horizon)
        rows.append({"key": k, "label": label, "post_hoc": k == "P4",
                     "measured": {"fees_window_usd": round(v["fees_window"], 2), "days": v["n_days"],
                                  "max_drawdown_pct": round(v["max_dd_pct"], 1), "final_equity_usd": round(v["final_equity"], 0)},
                     "median_months_active": round(float(np.median(months)), 1),
                     "still_trading_at_horizon_pct": round(100 * float(alive.mean()), 1),
                     "lifetime_fees_mean": round(float(fees.mean()), 2),
                     "lifetime_fees_p5": round(float(np.percentile(fees, 5)), 2),
                     "lifetime_fees_p95": round(float(np.percentile(fees, 95)), 2),
                     "trader_equity_median": round(float(np.median(eq)), 0),
                     "lifetime_fees_total": round(float(fees.mean()) * n_out, 0),
                     "_fees": fees})
    base = rows[0]["_fees"]
    for r in rows:
        diff = r.pop("_fees") - base
        r["fees_vs_today_mean"] = round(float(diff.mean()), 2)
        boot = np.random.default_rng(s + 1).choice(diff, size=(400, len(diff))).mean(axis=1)
        r["fees_vs_today_ci95"] = [round(float(np.percentile(boot, 2.5)), 2), round(float(np.percentile(boot, 97.5)), 2)]
        r["fees_vs_today_pct"] = round(100 * float(diff.mean()) / max(1e-9, float(base.mean())), 1)
    return {"ok": True, "rows": rows,
            "inputs": {"quit_drawdown_pct": q * 100, "base_churn_pct_month": c * 100, "horizon_months": h_m,
                       "traders": n_out, "seed": s, "market": market, "simulated_traders_per_rule": n_sim},
            "source": "research/audit2/out/admission_flow.json (hourly equity paths and fees, 12 weeks)",
            "data_span_utc": span,
            "method": ("Each simulated trader starts at $%s and lives through the measured weeks again, resampled as whole "
                       "7-day blocks; every rule sees the same weeks. A trader stops when the account is the chosen "
                       "drawdown below its peak, or leaves at the unrelated churn rate. Fees per day follow each rule's "
                       "measured fees, scaled by the trader's equity. %d simulated traders per rule." % (f"{acct:,.0f}", n_sim)),
            "assumed": ["quit rule (drawdown from peak)", "unrelated churn", "future weeks look like these 12",
                        "fees scale with equity"],
            "not_measured": "Retention. This model converts measured drawdowns into fees under an assumed quit rule; "
                            "the 90-day pilot would measure retention."}


def sensitivity(base_churn="3", horizon_months="24", seed="17", market="measured"):
    """Sentinel (P3 and P4) lifetime fees vs today's per-bot check across quit thresholds."""
    out = []
    for qd in (20, 30, 40, 50, 60, 70):
        res = cohort(qd, base_churn, horizon_months, 1, seed, market)
        r = {x["key"]: x for x in res["rows"]}
        out.append({"quit_drawdown_pct": qd, "P1_fees": r["P1"]["lifetime_fees_mean"],
                    "P2_vs_P1_pct": r["P2"]["fees_vs_today_pct"], "P3_vs_P1_pct": r["P3"]["fees_vs_today_pct"],
                    "P4_vs_P1_pct": r["P4"]["fees_vs_today_pct"],
                    "P1_still_trading_pct": r["P1"]["still_trading_at_horizon_pct"],
                    "P4_still_trading_pct": r["P4"]["still_trading_at_horizon_pct"]})
    return {"ok": True, "rows": out, "base_churn_pct_month": float(base_churn), "horizon_months": float(horizon_months), "market": market}
