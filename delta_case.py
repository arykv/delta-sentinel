"""The case for Delta, in numbers this prototype produces.

Reads the audited continuous-account runs (research/audit/out/modes_*.json: one $40k account, two option bots,
17 Sep - 10 Dec 2026, every trade held to settlement, stop or margin call) and reports, per policy:
- what the account kept (final equity, P&L, worst drawdown, margin calls, stops);
- the option volume it sent to Delta (contracts, notional, premium);
- the trading fees Delta would have earned from it, from Delta's own published fee fields.

Fee rule (Delta India options, per leg): min(taker_commission_rate x spot x size,
premium_commission_rate x premium x size). The two rates are read from the public product API
(/v2/products/<option symbol>); the values used and when they were fetched are written to the output.
Entry fees are exact for the recorded fills. Early-exit fees (stops, margin calls) are estimated: the buy-back
premium is credit - P&L and the spot is the MARK:BTCUSD close at the exit hour. Settlement fees are not included.

    .venv/bin/python delta_case.py            # writes data/delta_case.json
"""
import json
import time
from pathlib import Path

HERE = Path(__file__).parent
RUNS = HERE / "research" / "audit" / "out"
OUT = HERE / "data" / "delta_case.json"
POLICIES = [("A_unmanaged", "Original bots, no protection"), ("B_stops", "Plain trailing stops"),
            ("D_fixed_0.22", "Fixed small size (0.22 BTC)"), ("C_v2", "Sentinel v2 (health gate + sizing)"),
            ("E_v3_tqe", "Sentinel v3 (v2 + trade-quality check)"), ("F_vol_target", "Volatility targeting"),
            ("H_matched_v3", "Tiny fixed size (0.05 BTC)")]
START = 40000.0
FALLBACK = {"taker_commission_rate": 0.0001, "premium_commission_rate": 0.035, "source": "fallback constants "
            "(values read from the public API on 16 Dec 2026; live fetch failed)", "fetched_utc": None}


def fee_rates():
    try:
        import requests
        t = requests.get("https://api.india.delta.exchange/v2/tickers", timeout=10,
                         params=dict(contract_types="call_options", underlying_asset_symbols="BTC")).json()["result"]
        sym = t[len(t) // 2]["symbol"]
        p = requests.get(f"https://api.india.delta.exchange/v2/products/{sym}", timeout=10).json()["result"]
        return {"taker_commission_rate": float(p["taker_commission_rate"]),
                "premium_commission_rate": float(p["product_specs"]["premium_commission_rate"]),
                "source": f"Delta India public API /v2/products/{sym}", "fetched_utc": time.time()}
    except Exception:
        return dict(FALLBACK)


def spot_at():
    bars = json.loads((HERE / "data" / "btc_1h.json").read_text())
    closes = {b["time"] + 3600: b["close"] for b in bars}          # candle time is the bar open; close at +1h
    keys = sorted(closes)

    def at(t):
        import bisect
        i = bisect.bisect_right(keys, t) - 1
        return closes[keys[max(i, 0)]]
    return at


def leg_fee(rates, S, premium, size):
    return min(rates["taker_commission_rate"] * S * size, rates["premium_commission_rate"] * premium * size)


def policy_row(key, label, rates, at):
    run = json.loads((RUNS / f"modes_{key}.json").read_text())["continuous"]
    trades, st = run["trades"], run["stats"]
    entry_fee = exit_fee = notional = premium = contracts = 0.0
    exits = {}
    for t in trades:
        size, S = t["size"], t["S_fill"]
        contracts += 2 * size / 0.001                                 # option contract value 0.001 BTC; two legs
        notional += 2 * size * S
        premium += sum(t["fill_marks"]) * size
        entry_fee += sum(leg_fee(rates, S, m, size) for m in t["fill_marks"])
        exits[t["exit"]] = exits.get(t["exit"], 0) + 1
        if t["exit"] in ("stop", "margin_call"):
            buyback = max(t["credit"] - t["pnl"], 0.0)                 # total paid to close both legs
            Sx = at(t["exit_t"])
            exit_fee += min(rates["taker_commission_rate"] * Sx * size * 2, rates["premium_commission_rate"] * buyback)
            contracts += 2 * size / 0.001
            notional += 2 * size * Sx
    final = run["final"]
    return {"key": key, "label": label, "trades": len(trades), "exits": exits, "final_equity": round(final, 2),
            "pnl": round(final - START, 2), "return_pct": round((final / START - 1) * 100, 2),
            "max_drawdown_pct": round(st["mdd"] * 100, 2), "worst_day_pct": round(st["worst_day"] * 100, 2),
            "longest_underwater_h": st["longest_underwater_h"], "option_contracts": round(contracts),
            "option_notional_usd": round(notional), "premium_usd": round(premium, 2),
            "delta_fees_usd": round(entry_fee + exit_fee, 2), "delta_fees_entry_usd": round(entry_fee, 2),
            "delta_fees_exit_est_usd": round(exit_fee, 2), "margin_calls": exits.get("margin_call", 0),
            "stops": exits.get("stop", 0)}


def build():
    rates, at = fee_rates(), spot_at()
    rows = [policy_row(k, label, rates, at) for k, label in POLICIES]
    by = {r["key"]: r for r in rows}
    a, e = by["A_unmanaged"], by["E_v3_tqe"]
    return {"generated_utc": time.time(), "account_usd": START, "window": "17 Sep - 10 Dec 2026 (12 weeks), BTC options",
            "accounting": "continuous: one account, positions held across weeks to settlement, stop or margin call",
            "fee_rates": rates, "policies": rows,
            "headline": {"capital_kept_usd": round(e["final_equity"] - a["final_equity"], 2),
                         "drawdown_pp": round(e["max_drawdown_pct"] - a["max_drawdown_pct"], 2),
                         "margin_calls_avoided": a["margin_calls"] - e["margin_calls"],
                         "fees_given_up_usd": round(a["delta_fees_usd"] - e["delta_fees_usd"], 2),
                         "volume_given_up_pct": round((1 - e["option_notional_usd"] / a["option_notional_usd"]) * 100, 1)
                         if a["option_notional_usd"] else None},
            "caveats": ["One account, two stylised short-volatility bots, one 12-week window: an illustration, "
                        "not a forecast for Delta's user base.",
                        "Sentinel v3 still lost money here (it beat the unprotected bots, v2 and fixed sizing, "
                        "but not cash or a tiny 0.05 BTC position).",
                        "Fees: entry fees exact for recorded fills; early-exit fees estimated; settlement fees excluded.",
                        "Retention (traders staying because their account survived) is the argument; this prototype "
                        "does not measure churn, and no churn figure is claimed."]}


if __name__ == "__main__":
    res = build()
    OUT.write_text(json.dumps(res, indent=1))
    print(json.dumps(res["fee_rates"]))
    for r in res["policies"]:
        print(f"{r['label']:<42} end ${r['final_equity']:>9,.0f} ({r['return_pct']:+6.1f}%)  mdd {r['max_drawdown_pct']:6.1f}%  "
              f"mc {r['margin_calls']}  stops {r['stops']:>2}  trades {r['trades']:>3}  notional ${r['option_notional_usd']:>10,}  "
              f"fees ${r['delta_fees_usd']:>7,.2f}")
    print(json.dumps(res["headline"]))
