"""Shared helpers for audit2 (research only; nothing outside research/audit2/ is written or changed).

* Market data are read ONLY from the existing caches (data/raw, research/cache/raw). A cache miss raises instead of
  fetching, so no network call is made and no file is added outside research/audit2/.
* Fees reuse delta_case.py's own leg_fee() and spot_at() by import; the fee rates are the ones recorded in
  data/delta_case.json["fee_rates"] (no live fetch), so results are reproducible.
"""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESEARCH = ROOT / "research"
OUT = Path(__file__).resolve().parent / "out"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(ROOT))

import common  # noqa: E402  (sets the read-through cache; we then forbid network on a miss)
import marketdata  # noqa: E402


def _cache_only(path, params):
    key = hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
    for d in (marketdata.RAW, common.CACHE):
        f = d / f"{key}.json"
        if f.exists():
            return json.loads(f.read_text())
    raise RuntimeError(f"cache miss (network disabled in audit2): {path} {params}")


marketdata._get = _cache_only
common._get = _cache_only

import delta_case  # noqa: E402  (import only; its __main__ block is not run)

START = 40000.0
MODES = ["A_unmanaged", "B_stops", "C_v2", "D_fixed_0.22", "E_v3_tqe", "F_vol_target", "G_drawdown_only",
         "H_matched_v3", "K_fixed_fractional", "T_drawdown"]


def load_cont(name):
    return json.loads((RESEARCH / "audit" / "out" / f"modes_{name}.json").read_text())["continuous"]


def fee_rates():
    return json.loads((ROOT / "data" / "delta_case.json").read_text())["fee_rates"]


_AT = None


def spot_at():
    global _AT
    if _AT is None:
        _AT = delta_case.spot_at()
    return _AT


def fees(trades, end_t=None, rates=None):
    """delta_case.policy_row()'s fee/notional arithmetic, restricted to events at or before end_t:
    entry fees for fills with t_fill <= end_t (exact), early-exit fees (stop / margin call) with exit_t <= end_t
    (estimated exactly as delta_case does), settlement fees excluded (as delta_case)."""
    rates = rates or fee_rates()
    at = spot_at()
    end_t = float("inf") if end_t is None else end_t
    entry = exit_ = notional = premium = contracts = 0.0
    n = 0
    for t in trades:
        if t["t_fill"] > end_t:
            continue
        n += 1
        size, S = t["size"], t["S_fill"]
        contracts += 2 * size / 0.001
        notional += 2 * size * S
        premium += sum(t["fill_marks"]) * size
        entry += sum(delta_case.leg_fee(rates, S, m, size) for m in t["fill_marks"])
        if t["exit"] in ("stop", "margin_call") and t["exit_t"] <= end_t:
            buyback = max(t["credit"] - t["pnl"], 0.0)
            Sx = at(t["exit_t"])
            exit_ += min(rates["taker_commission_rate"] * Sx * size * 2, rates["premium_commission_rate"] * buyback)
            contracts += 2 * size / 0.001
            notional += 2 * size * Sx
    return {"trades_filled": n, "delta_fees_usd": entry + exit_, "delta_fees_entry_usd": entry,
            "delta_fees_exit_est_usd": exit_, "option_notional_usd": notional, "premium_usd": premium,
            "option_contracts": contracts}


def mdd(eq, start=START):
    import numpy as np
    eq = np.asarray(eq, float)
    peak = np.maximum.accumulate(np.concatenate([[start], eq]))[1:]
    return float((eq / peak - 1).min())
