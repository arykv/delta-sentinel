"""Pre-trade check, version 1: the one call an exchange's algo platform would make before a bot's new order.

POST /api/v1/precheck with a JSON body (the same fields as supervisor.evaluate; `order` is required):
    {"positions": [...], "S0": spot, "t0": snapshot unix time, "budget": USD,
     "order": {"bot": "...", "qty": BTC, "legs": [{"kind": "C"|"P", "K": strike, "settle": unix, "mark": USD,
                                                    "bid": USD|null, "ask": USD|null, "sym": "...", "side": "sell"|"buy"}]},
     "stress": {"set": "admission"} (optional), "quotes_max_age_s": seconds (optional)}

Answer (HTTP 200): decision APPROVE | REDUCE | BLOCK | HOLD, the size allowed, the stress numbers behind it and one
plain-words reason. Only the budget rule runs here: it reprices every held leg and the new order with Black-Scholes at
each leg's own implied vol under the stress scenarios. The market-health lock and the AI trade-quality check are
separate, slower layers and are not part of v1.

Failure semantics are fail-closed for NEW risk: a malformed request answers HTTP 400 with decision BLOCK and
allowed 0, and the caller must treat a timeout or any non-200 the same way. Sentinel never blocks a reduce-only order:
those do not go through this call.
"""
import time

import supervisor

API = "sentinel.precheck.v1"


def precheck(req, now=None):
    t0 = time.perf_counter()
    if not isinstance(req, dict):
        raise supervisor.Invalid("request must be a JSON object")
    if not isinstance(req.get("order"), dict):
        raise supervisor.Invalid("order is required: this call checks a new order before it is sent")
    r = supervisor.evaluate(req, now=now)
    o = r["order"]
    out = {
        "api": API,
        "decision": o["decision"],
        "requested_btc": o["requested"],
        "allowed_btc": o["allowed"],
        "budget_usd": r["budget"],
        "stress_before_usd": o["stress_before"],
        "stress_if_full_usd": o.get("stress_full"),
        "stress_if_allowed_usd": o.get("stress_at_allowed"),
        "order_alone_usd": o.get("stress_alone"),
        "worst_scenario": r.get("worst_scenario"),
        "reason": " ".join(o.get("why") or []),
        "flags": o.get("flags") or [],
        "layers": {"budget_rule": "checked", "market_health_lock": "not in v1", "ai_trade_quality": "not in v1"},
        "fail_mode": "closed for new risk: on a timeout, an error or HTTP 400, send nothing new",
    }
    out["compute_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return out


def refusal(msg):
    """The body for HTTP 400: a refused request is a BLOCK of new risk, never an implicit approve."""
    return {"api": API, "decision": "BLOCK", "allowed_btc": 0.0, "error": msg,
            "fail_mode": "closed for new risk: on a timeout, an error or HTTP 400, send nothing new"}
