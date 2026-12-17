"""Pre-trade check, version 1: the one call an exchange's algo platform would make before a bot's new order.

POST /api/v1/precheck with a JSON body (the same fields as supervisor.evaluate; `order` is required):
    {"positions": [...], "S0": spot, "t0": snapshot unix time, "budget": USD,
     "order": {"bot": "...", "qty": BTC, "legs": [{"kind": "C"|"P", "K": strike, "settle": unix, "mark": USD,
                                                    "bid": USD|null, "ask": USD|null, "sym": "...", "side": "sell"|"buy"}]},
     "stress": {"set": "admission"} (optional), "quotes_max_age_s": seconds (optional)}

Answer (HTTP 200): decision APPROVE | REDUCE | BLOCK | HOLD, the size allowed, the stress numbers behind it, one
plain-words reason and `reasons`, a list of machine-readable codes (MARKET_HEALTH_LOCK, OVER_BUDGET, STALE_QUOTES,
STALE_SIGNAL; empty when the full order is approved). Two layers run:
- the budget rule: it reprices every held leg and the new order with Black-Scholes at each leg's own implied vol
  under the stress scenarios and keeps the largest size that fits;
- the market-health lock, read from `health`, which the caller injects (a dict shaped like server.live_health's
  answer, or a zero-argument function returning one, called only when the budget rule runs). The server computes it at
  most once per hourly bar and caches it, so no request waits for it except the first of a bar. When the lock is on
  and the order adds risk (its full size raises the book's stress), the answer is BLOCK with `allowed_if_unlocked`,
  what the budget rule alone allows. If the lookup fails or no health is supplied, the layer reads "unavailable" with
  the error and does not block: an outage of the candle feed must not halt all trading, and the budget rule still
  fails closed on its own.
The AI trade-quality check (a volatility forecast and 10,000 simulated price paths) takes seconds per order, so it is
not part of v1. When the order does not fit and the supervisor finds a hedge (protective wings, or a BTCUSD perpetual
when the loss is one-sided), the answer carries it as `hedge`; wing prices are Black-Scholes model prices.

Retries and duplicates (optional fields): a bot that sends `signal_id` gets the same answer for the same id and the
same body (marked "replayed", nothing recomputed), and HTTP 409 if the same id comes back with a different body, so a
retry can never be decided twice or swapped for a bigger order. A bot that sends `signal_ts` (unix seconds) is refused
with BLOCK when the signal is older than `max_signal_age_s` (default 30 s, at most 300) or more than 60 s in the future.
The id store is in this server process only. Ids are kept 24 h and never evicted early; when 10,000 are held, new ids
are refused (fail closed). Send `signal_ts` too, so an id replayed after 24 h is refused as stale. A production
deployment would authenticate callers and keep a store and quota per caller, so one caller cannot use up the ids
for others. Answers that allow nothing (BLOCK, HOLD, stale, health lock) are not stored. A replay returns the stored
answer as it was, including the market health it was decided under: the health lookup is not called for a replay, and
the lock is not applied again to an id already answered (the platform may already have sent that order).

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


def precheck(req, now=None, health=None):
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
    out = _check(req, now, wall, health)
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


HEALTH_KEYS = ("health", "driver", "locked", "locked_since", "unlocks_at", "low", "lock_rule", "bar", "computed_utc")


def _utc(t):
    return time.strftime("%d %b %H:%M UTC", time.gmtime(t))


def _health_layer(health):
    """The market-health lock layer from an injected reading. Never raises: a missing or failed lookup is reported as
    "unavailable" with the error and does not block (the choice is documented in docs/PRECHECK_API.md)."""
    if health is None:
        return {"status": "unavailable", "error": "no market-health lookup was supplied to this call"}
    try:
        h = health() if callable(health) else health
    except Exception as e:                               # the lookup failed: report it, do not block on it
        return {"status": "unavailable", "error": f"{type(e).__name__}: {str(e)[:200]}"}
    if not isinstance(h, dict) or h.get("error") or not isinstance(h.get("locked"), bool) \
            or isinstance(h.get("health"), bool) or not isinstance(h.get("health"), (int, float)):
        err = h.get("error") if isinstance(h, dict) and h.get("error") else "the health lookup returned no reading"
        return {"status": "unavailable", "error": str(err)[:240]}
    out = {"status": "checked"}
    for k in HEALTH_KEYS:
        v = h.get(k)
        if v is None:
            continue
        out[k] = v if k == "locked" else round(float(v), 1) if k in ("health", "low") else \
            int(v) if k in ("locked_since", "unlocks_at", "bar", "computed_utc") else str(v)
    return out


def _hedge(o):
    """The supervisor's hedge for an order that does not fit, in the precheck's field names. None when there is none."""
    out = {}
    w = o.get("hedge_wings")
    if w:
        out["wings"] = {"size_btc": w["size"], "width_pct": w["width_pct"], "stress_after_usd": w["stress_after"],
                        "premium_usd": w["premium_paid"],
                        "legs": [{"side": "buy", "kind": x["kind"], "K": x["K"], "settle": x["settle"],
                                  "qty_btc": x["qty_btc"], "model_price_usd": x["model_price"]} for x in w["legs"]],
                        "prices": "Black-Scholes model prices at the sold leg's own implied vol (no smile), nearest 500 "
                                  "strike: check them against the live ask before sending"}
    p = o.get("hedge")
    if p:
        out["perp"] = {"side": p["side"], "size_btc": abs(p["perp_btc"]), "stress_after_usd": p["stress_after"],
                       "est_cost_usd": p["est_cost"],
                       "note": "A BTCUSD perpetual protects only inside the tested moves; check the wider grid."}
    if out:
        out["note"] = ("An alternative to shrinking: the order with these legs added fits the budget. The decision above "
                       "is the budget rule's; sending a hedge instead is the bot's or the trader's choice.")
    return out or None


def _check(req, now, wall, health=None):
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
                    "flags": ["stale_signal"], "reasons": ["STALE_SIGNAL"], "signal_age_s": round(age, 1),
                    "layers": {"budget_rule": "not run (stale signal)", "market_health_lock": "not run (stale signal)",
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
        "reasons": [],
        "layers": {"budget_rule": "checked", "market_health_lock": None, "ai_trade_quality": "not in v1"},
        "fail_mode": FAIL,
    }
    if o["decision"] == "HOLD":
        out["reasons"].append("STALE_QUOTES")
    if (o.get("stale_quotes") or {}).get("decision_if_fresh", o["decision"]) in ("REDUCE", "BLOCK"):
        out["reasons"].append("OVER_BUDGET")
    mh = _health_layer(health)
    out["layers"]["market_health_lock"] = mh["status"]
    out["market_health"] = mh
    adds_risk = (o.get("stress_full") or 0.0) > o["stress_before"] + 1e-6
    if mh.get("locked") and adds_risk:
        out.update(decision_if_unlocked=o["decision"], allowed_if_unlocked=o["allowed"], decision="BLOCK",
                   allowed_btc=0.0, stress_if_allowed_usd=o["stress_before"])
        out["reasons"].insert(0, "MARKET_HEALTH_LOCK")
        low = f" (lowest {mh['low']:.0f} since {_utc(mh['locked_since'])})" if "low" in mh and "locked_since" in mh else ""
        lift = f" until {_utc(mh['unlocks_at'])} unless health falls below 40 again" if "unlocks_at" in mh else ""
        out["reason"] = (f"Market-health lock is on: BTC market health is {mh['health']:.0f}/100{low}. New risk pauses"
                         f"{lift}; exits stay allowed. The budget rule alone would allow {o['allowed']:.3f} BTC "
                         f"({o['decision']}): " + out["reason"]).strip()
    elif mh.get("locked"):
        out["reason"] += (" The market-health lock is on, but this order lowers the book's stress (it offsets existing "
                          "risk), so the lock does not block it.")
    if out["decision"] in ("REDUCE", "BLOCK") and "MARKET_HEALTH_LOCK" not in out["reasons"]:
        hg = _hedge(o)
        if hg:
            out["hedge"] = hg
    out["compute_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return out


def refusal(msg, code="BAD_REQUEST"):
    """The body for HTTP 400 or 409: a refused request is a BLOCK of new risk, never an implicit approve."""
    return {"api": API, "decision": "BLOCK", "allowed_btc": 0.0, "error": msg, "reasons": [code],
            "fail_mode": "closed for new risk: on a timeout, an error or HTTP 400, send nothing new"}
