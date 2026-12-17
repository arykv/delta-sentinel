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

Retries and duplicates (optional fields): a bot that sends `signal_id` gets the same answer for the same id and the
same body (marked "replayed", nothing recomputed), and HTTP 409 if the same id comes back with a different body, so a
retry can never be decided twice or swapped for a bigger order. A bot that sends `signal_ts` (unix seconds) is refused
with BLOCK when the signal is older than `max_signal_age_s` (default 30 s, at most 300) or more than 60 s in the future.
The id store is in this server process only. Ids are kept 24 h and never evicted early; when 10,000 are held, new ids
are refused (fail closed). Send `signal_ts` too, so an id replayed after 24 h is refused as stale. A production
deployment would authenticate callers and keep a store and quota per caller, so one caller cannot use up the ids
for others. Answers that allow nothing (BLOCK, HOLD, stale) are not stored.

Failure semantics are fail-closed for NEW risk: a malformed request answers HTTP 400 with decision BLOCK and
allowed 0, and the caller must treat a timeout or any non-200 the same way. Sentinel never blocks a reduce-only order:
those do not go through this call.
"""
import hashlib
import json
import threading
import time
from collections import OrderedDict

import supervisor

API = "sentinel.precheck.v1"


_SEEN = OrderedDict()            # signal_id -> (body hash, answer, time stored)
_SEEN_LOCK = threading.Lock()
_SEEN_MAX, _SEEN_TTL_S = 10000, 86400
FAIL = "closed for new risk: on a timeout, an error or HTTP 400, send nothing new"


class Conflict(supervisor.Invalid):
    """The same signal_id arrived with a different body (HTTP 409)."""


def _body_hash(req):
    return hashlib.sha256(json.dumps({k: v for k, v in req.items() if k != "signal_id"}, sort_keys=True,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


def precheck(req, now=None):
    if not isinstance(req, dict):
        raise supervisor.Invalid("request must be a JSON object")
    sid = req.get("signal_id")
    if sid is not None and (not isinstance(sid, str) or not 1 <= len(sid) <= 128):
        raise supervisor.Invalid("signal_id must be a string of 1 to 128 characters")
    wall = time.time()
    if sid is not None:
        h = _body_hash(req)
        with _SEEN_LOCK:
            while _SEEN and next(iter(_SEEN.values()))[2] < wall - _SEEN_TTL_S:
                _SEEN.popitem(last=False)
            if sid in _SEEN:
                if _SEEN[sid][0] != h:
                    raise Conflict(f"signal_id {sid!r} was already checked with a different body; send a new id")
                return dict(_SEEN[sid][1], replayed=True)
            if len(_SEEN) >= _SEEN_MAX:        # never evict an id before its 24 h: that would let it be decided twice
                raise supervisor.Invalid("too many signal ids in the last 24 h on this server; new ids are refused "
                                         "(fail closed) until older ones expire")
    out = _check(req, now, wall)
    if sid is not None and not out.get("allowed_btc"):
        # nothing new may be sent, so deciding this id again later is harmless: don't spend store space on it
        return dict(out, signal_id=sid, replayed=False)
    if sid is not None:
        out["signal_id"] = sid
        with _SEEN_LOCK:
            if sid in _SEEN and _SEEN[sid][0] != h:   # a concurrent first call with another body won the race
                raise Conflict(f"signal_id {sid!r} was already checked with a different body; send a new id")
            _SEEN.setdefault(sid, (h, out, wall))
    return dict(out, replayed=False) if sid is not None else out


def _check(req, now, wall):
    t0 = time.perf_counter()
    ts = req.get("signal_ts")
    if ts is not None:
        max_age = req.get("max_signal_age_s", 30)
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or isinstance(max_age, bool) \
                or not isinstance(max_age, (int, float)) or not 1 <= max_age <= 300:
            raise supervisor.Invalid("signal_ts must be unix seconds and max_signal_age_s a number from 1 to 300")
        age = wall - ts
        if age > max_age or age < -60:
            return {"api": API, "decision": "BLOCK", "requested_btc": None, "allowed_btc": 0.0,
                    "reason": (f"Stale signal: it is {age:.0f} s old and the limit is {max_age:g} s, so nothing new is "
                               "sent; the bot should re-decide on fresh data.") if age > 0 else
                              f"Signal time is {-age:.0f} s in the future; check the bot's clock. Nothing new is sent.",
                    "flags": ["stale_signal"], "signal_age_s": round(age, 1),
                    "layers": {"budget_rule": "not run (stale signal)", "market_health_lock": "not in v1",
                               "ai_trade_quality": "not in v1"},
                    "fail_mode": FAIL, "compute_ms": round((time.perf_counter() - t0) * 1000, 2)}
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
        "fail_mode": FAIL,
    }
    out["compute_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return out


def refusal(msg):
    """The body for HTTP 400: a refused request is a BLOCK of new risk, never an implicit approve."""
    return {"api": API, "decision": "BLOCK", "allowed_btc": 0.0, "error": msg,
            "fail_mode": "closed for new risk: on a timeout, an error or HTTP 400, send nothing new"}
