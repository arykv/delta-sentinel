"""Delta Exchange India TESTNET (Demo account) client for Sentinel, plus pure decision -> order planning.

TESTNET ONLY. The base URL is fixed to https://cdn-ind.testnet.deltaex.org ("Testnet(Demo Account)" in Delta's REST
docs). Production (api.india.delta.exchange), Delta Global (api.delta.exchange) and every other host are refused,
at construction and again on every request. The only override is an http(s) base URL on 127.0.0.1 / localhost, for a
local mock server in tests.

Credentials come from DELTA_TESTNET_API_KEY / DELTA_TESTNET_API_SECRET (or explicit constructor args). They are never
printed, logged, returned, or put in an exception; status() reports only whether a key is configured and its last 4
characters. Request signing follows the docs: hex HMAC-SHA256(secret, method + timestamp + path + query_string + body),
where query_string carries its leading "?" and body is the exact JSON string sent.

Safety rails on every order: side buy|sell, order_type limit_order|market_order, integer size 1..MAX_ORDER_CONTRACTS,
a client_order_id (<= 32 chars, [A-Za-z0-9_]) that this client refuses to send twice. POST/PUT/DELETE are never
retried; a write with no response raises DeltaError("outcome_unknown") and the order must be looked up
(order_by_client_id) before anything is resent. A GET retries once on a connection error. Redirects are not followed
(requests would forward the api-key/signature headers). Every request has a 10 s timeout.

Pure functions (no network) map a Sentinel gate receipt or an options-book delta to order intents, so the server can
preview them before a human confirms; execute() then sends confirmed intents leg by leg and stops at the first failure.
"""
import hashlib
import hmac
import json
import os
import re
import sys
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import urlsplit

import requests

TESTNET_BASE = "https://cdn-ind.testnet.deltaex.org"
LOCAL_HOSTS = ("127.0.0.1", "localhost")
ENV_KEY = "DELTA_TESTNET_API_KEY"
ENV_SECRET = "DELTA_TESTNET_API_SECRET"
TIMEOUT_S = 10.0
MAX_ORDER_CONTRACTS = 50            # hard cap per order call (BTCUSD perpetual: 1 contract = 0.001 BTC)
ORDER_TYPES = ("limit_order", "market_order")
SIDES = ("buy", "sell")
USER_AGENT = f"python-{sys.version_info.major}.{sys.version_info.minor} delta-sentinel-testnet"
CID_RE = re.compile(r"[A-Za-z0-9_]{1,32}")
SYMBOL_RE = re.compile(r"[A-Za-z0-9_\-]{1,40}")
DECISIONS = ("allowed", "partial", "blocked", "hold", "rejected", "no_order")
_LEG_TAG = {"reduce_only": "r", "opening": "o", "hedge": "h"}
_ORDER_FIELDS = ("id", "client_order_id", "product_id", "product_symbol", "side", "size", "unfilled_size",
                 "order_type", "limit_price", "reduce_only", "post_only", "state", "average_fill_price", "created_at")


class DeltaError(Exception):
    """Clean, secret-free failure: code (exchange error code or a local one), message, optional HTTP status/context."""

    def __init__(self, code, message="", http_status=None, context=None):
        self.code, self.message = str(code), str(message)
        self.http_status, self.context = http_status, context
        super().__init__(f"{self.code}: {self.message}" if self.message else self.code)

    def to_dict(self):
        return {"code": self.code, "message": self.message, "http_status": self.http_status, "context": self.context}


class _Secret:
    """Holds a credential; repr/str never show it, and json.dumps refuses it."""
    __slots__ = ("_v",)

    def __init__(self, v):
        self._v = v

    def reveal(self):
        return self._v

    def __repr__(self):
        return "<redacted>"

    __str__ = __repr__


def sign(secret, method, timestamp, path, query_string="", payload=""):
    """Delta signature: hex HMAC-SHA256(secret, method + timestamp + path + query_string + payload)."""
    msg = f"{method}{timestamp}{path}{query_string}{payload}"
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def check_base_url(url):
    """Return the normalized base URL if it is the Delta India testnet or a 127.0.0.1/localhost mock; else raise.

    The refused URL is not echoed (it could carry userinfo)."""
    refuse = DeltaError("refused_base_url", f"only the Delta India testnet ({TESTNET_BASE}) or a 127.0.0.1/localhost "
                                            "mock is allowed; production and Delta Global are refused")
    if not isinstance(url, str):
        raise refuse
    u = url.strip().rstrip("/")
    if u == TESTNET_BASE:
        return u
    try:
        p = urlsplit(u)
        port_ok = p.port is None or 0 < p.port < 65536
    except ValueError:
        raise refuse from None
    if (p.scheme in ("http", "https") and p.hostname in LOCAL_HOSTS and port_ok and p.username is None
            and p.password is None and p.path == "" and not p.query and not p.fragment and "@" not in p.netloc):
        return u
    raise refuse


def _query_string(query):
    """'?k=v&k2=v2' from simple values, unencoded like the docs' example; '' when empty."""
    if not query:
        return ""
    parts = []
    for k, v in query.items():
        v = str(v)
        if not re.fullmatch(r"[A-Za-z0-9_]+", k) or not re.fullmatch(r"[A-Za-z0-9_,.\-]+", v):
            raise DeltaError("invalid_query", f"unsafe query parameter {k!r}")
        parts.append(f"{k}={v}")
    return "?" + "&".join(parts)


def _pos_int(x, name):
    if type(x) is not int or x <= 0:
        raise DeltaError("invalid_order", f"{name} must be a positive integer")
    return x


def _price(x):
    if isinstance(x, bool) or not isinstance(x, (int, float, str, Decimal)):
        raise DeltaError("invalid_order", "limit_price must be a number")
    try:
        d = Decimal(str(x).strip())
    except InvalidOperation:
        raise DeltaError("invalid_order", "limit_price must be a number") from None
    if not d.is_finite() or d <= 0:
        raise DeltaError("invalid_order", "limit_price must be a positive finite number")
    return format(d.normalize(), "f")


def validate_order(product, side, size, order_type, limit_price=None, reduce_only=False, client_order_id=None,
                   post_only=False):
    """Check one order against the hard rails; return the exact JSON body for POST /v2/orders. Raises DeltaError.

    post_only=True (limit orders only) adds Delta's "post_only": true: the order may only rest on the book as a maker;
    the exchange rejects or cancels it instead of letting it cross the spread. Not sent at all when False."""
    body = {}
    if isinstance(product, str):
        if not SYMBOL_RE.fullmatch(product):
            raise DeltaError("invalid_order", "product symbol is malformed")
        body["product_symbol"] = product                 # docs: send exactly one of product_id / product_symbol
    else:
        body["product_id"] = _pos_int(product, "product_id")
    if side not in SIDES:
        raise DeltaError("invalid_order", "side must be 'buy' or 'sell'")
    if order_type not in ORDER_TYPES:
        raise DeltaError("invalid_order", "order_type must be limit_order or market_order")
    if type(size) is not int or size <= 0:
        raise DeltaError("invalid_order", "size must be a positive integer number of contracts")
    if size > MAX_ORDER_CONTRACTS:
        raise DeltaError("size_cap", f"size {size} exceeds the per-order cap of {MAX_ORDER_CONTRACTS} contracts")
    if type(reduce_only) is not bool:
        raise DeltaError("invalid_order", "reduce_only must be True or False")
    if type(post_only) is not bool:
        raise DeltaError("invalid_order", "post_only must be True or False")
    if post_only and order_type != "limit_order":
        raise DeltaError("invalid_order", "post_only is only allowed with limit_order")
    if not (isinstance(client_order_id, str) and CID_RE.fullmatch(client_order_id)):
        raise DeltaError("invalid_order", "client_order_id is required: 1-32 chars of [A-Za-z0-9_]")
    body.update(size=size, side=side, order_type=order_type)
    if order_type == "limit_order":
        if limit_price is None:
            raise DeltaError("invalid_order", "limit_order needs a limit_price")
        body["limit_price"] = _price(limit_price)
    elif limit_price is not None:
        raise DeltaError("invalid_order", "market_order must not carry a limit_price")
    body["reduce_only"] = reduce_only
    if post_only:
        body["post_only"] = True
    body["client_order_id"] = client_order_id
    return body


def _order_summary(o):
    return {k: o.get(k) for k in _ORDER_FIELDS} if isinstance(o, dict) else {}


class TestnetClient:
    """Delta India testnet REST client. Public: product, ticker. Signed: positions, open_orders, wallet_balances,
    order_by_client_id, place_order, edit_order, cancel_order."""

    def __init__(self, api_key=None, api_secret=None, base_url=TESTNET_BASE, timeout=TIMEOUT_S, clock=time.time,
                 session=None):
        self.base_url = check_base_url(base_url)
        if api_key is None and api_secret is None:
            api_key, api_secret = os.environ.get(ENV_KEY), os.environ.get(ENV_SECRET)
        self._key = _Secret(api_key.strip()) if isinstance(api_key, str) and api_key.strip() else None
        self._secret = _Secret(api_secret.strip()) if isinstance(api_secret, str) and api_secret.strip() else None
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= TIMEOUT_S:
            raise ValueError(f"timeout must be in (0, {TIMEOUT_S:g}] seconds")
        self.timeout = float(timeout)
        self._clock = clock
        if session is None:
            session = requests.Session()
            if self.base_url != TESTNET_BASE:
                session.trust_env = False                  # local mock: ignore proxy env vars
        self._session = session
        self._sent_cids = set()                            # client_order_ids already sent (or attempted) by this client

    # ---- status, no secrets -------------------------------------------------------------------------------------
    def configured(self):
        return self._key is not None and self._secret is not None

    def _last4(self):
        k = self._key.reveal() if self._key else ""
        return k[-4:] if len(k) >= 8 else ("****" if k else None)

    def status(self):
        return {"exchange": "Delta Exchange India testnet (Demo account)", "base_url": self.base_url,
                "mode": "testnet" if self.base_url == TESTNET_BASE else "local-mock",
                "configured": self.configured(), "key_last4": self._last4(),
                "max_order_contracts": MAX_ORDER_CONTRACTS, "order_types": list(ORDER_TYPES)}

    def __repr__(self):
        s = self.status()
        return f"TestnetClient(mode={s['mode']!r}, configured={s['configured']}, key_last4={s['key_last4']!r})"

    __str__ = __repr__

    # ---- plumbing -----------------------------------------------------------------------------------------------
    def _scrub(self, text, extra=()):
        text = str(text)
        for s in (self._key.reveal() if self._key else None, self._secret.reveal() if self._secret else None, *extra):
            if s:
                text = text.replace(s, "[redacted]")
        return text

    def _err(self, code, message, http_status=None, context=None, extra=()):
        code = self._scrub(code, extra)[:64]
        message = self._scrub(message, extra)[:300]
        if context is not None:
            raw = self._scrub(json.dumps(context, default=str), extra)
            try:
                context = json.loads(raw)
            except ValueError:
                context = raw[:300]
        return DeltaError(code, message, http_status, context)

    def _request(self, method, path, query=None, body=None, auth=True):
        base = check_base_url(self.base_url)              # re-checked on every call, before anything is signed
        if auth and not self.configured():
            raise DeltaError("not_configured", f"set {ENV_KEY} and {ENV_SECRET} (testnet keys only)")
        qs = _query_string(query)
        payload = "" if body is None else json.dumps(body, separators=(",", ":"))
        url = base + path + qs
        attempts = 2 if method == "GET" else 1           # never retry a write
        sig, failure = None, None
        for attempt in range(attempts):
            headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"}
            if auth:
                ts = str(int(self._clock()))
                sig = sign(self._secret.reveal(), method, ts, path, qs, payload)
                headers.update({"api-key": self._key.reveal(), "timestamp": ts, "signature": sig})
            failure, resp = None, None
            try:
                resp = self._session.request(method, url, data=payload.encode("utf-8") if payload else None,
                                             headers=headers, timeout=self.timeout, allow_redirects=False)
            except requests.ConnectionError as e:          # includes ConnectTimeout
                failure = ("connection", f"{type(e).__name__}: {e}")
            except requests.Timeout as e:
                failure = ("timeout", f"{type(e).__name__}: {e}")
            except requests.RequestException as e:
                failure = ("request", f"{type(e).__name__}: {e}")
            if failure is None:
                return self._parse(resp, sig)
            if not (method == "GET" and failure[0] == "connection" and attempt == 0):
                break
        if method == "GET":
            raise self._err("network_error", f"{method} {path} failed: {failure[1]}", extra=(sig,))
        raise self._err("outcome_unknown", f"{method} {path} got no response ({failure[1]}); the exchange may or may "
                        "not have applied it. Check open orders / order_by_client_id before sending anything again.",
                        extra=(sig,))

    def _parse(self, resp, sig):
        status = resp.status_code
        if 300 <= status < 400:
            raise self._err("unexpected_redirect", f"HTTP {status}; redirects are not followed", status, extra=(sig,))
        try:
            env = resp.json()
        except ValueError:
            raise self._err(f"http_{status}", "non-JSON response", status, extra=(sig,)) from None
        if not isinstance(env, dict):
            raise self._err("bad_response", "response is not a JSON object", status, extra=(sig,))
        if env.get("success") is True and 200 <= status < 300:
            return env
        err = env.get("error") if isinstance(env.get("error"), dict) else {}
        code = err.get("code") or env.get("status") or {401: "unauthorized", 429: "rate_limited"}.get(status) \
            or f"http_{status}"
        message = err.get("message") or env.get("message") or ("request failed" if status >= 400 else "success=false")
        context = err.get("context")
        if status == 429:
            context = {"retry_after_ms": resp.headers.get("X-RATE-LIMIT-RESET")}
        raise self._err(code, message, status, context, extra=(sig,))

    # ---- public market data (no auth headers) -------------------------------------------------------------------
    def product(self, symbol="BTCUSD"):
        """GET /v2/products/{symbol}: id, contract_value, tick_size, state, ..."""
        if not (isinstance(symbol, str) and SYMBOL_RE.fullmatch(symbol)):
            raise DeltaError("invalid_symbol", "symbol is malformed")
        return self._request("GET", f"/v2/products/{symbol}", auth=False).get("result")

    def ticker(self, symbol="BTCUSD"):
        """GET /v2/tickers/{symbol}: mark_price, spot_price, quotes, ..."""
        if not (isinstance(symbol, str) and SYMBOL_RE.fullmatch(symbol)):
            raise DeltaError("invalid_symbol", "symbol is malformed")
        return self._request("GET", f"/v2/tickers/{symbol}", auth=False).get("result")

    # ---- signed reads -------------------------------------------------------------------------------------------
    def positions(self, product_id):
        """GET /v2/positions?product_id= (real-time; /v2/positions/margined can lag up to 10 s). -> {size, entry_price}"""
        return self._request("GET", "/v2/positions", {"product_id": _pos_int(product_id, "product_id")}).get("result")

    def open_orders(self, product_id):
        """GET /v2/orders?product_ids=&states=open,pending -> list of orders (summarized)."""
        env = self._request("GET", "/v2/orders", {"product_ids": _pos_int(product_id, "product_id"),
                                                  "states": "open,pending"})
        return [_order_summary(o) for o in (env.get("result") or [])]

    def wallet_balances(self):
        """GET /v2/wallet/balances -> {"balances": [...], "net_equity": meta.net_equity}"""
        env = self._request("GET", "/v2/wallet/balances")
        meta = env.get("meta") if isinstance(env.get("meta"), dict) else {}
        return {"balances": env.get("result") or [], "net_equity": meta.get("net_equity")}

    def order_by_client_id(self, client_order_id):
        """GET /v2/orders/client_order_id/{client_oid}: use after an outcome_unknown write, before any resend."""
        if not (isinstance(client_order_id, str) and CID_RE.fullmatch(client_order_id)):
            raise DeltaError("invalid_order", "client_order_id is malformed")
        return _order_summary(self._request("GET", f"/v2/orders/client_order_id/{client_order_id}").get("result"))

    # ---- signed writes (never retried) --------------------------------------------------------------------------
    def place_order(self, product, side, size, order_type, limit_price=None, reduce_only=False, client_order_id=None,
                    post_only=False):
        """POST /v2/orders. product: int -> product_id, str -> product_symbol (docs: send exactly one).
        post_only=True (limit orders only): maker-only, never crosses the spread.
        Returns the order summary plus "warnings" if the exchange echo differs from what was asked."""
        body = validate_order(product, side, size, order_type, limit_price, reduce_only, client_order_id, post_only)
        if client_order_id in self._sent_cids:
            raise DeltaError("duplicate_client_order_id", f"{client_order_id} was already sent by this client; look it "
                             "up with order_by_client_id instead of resending")
        self._sent_cids.add(client_order_id)              # recorded before sending: an unknown outcome blocks resends
        o = _order_summary(self._request("POST", "/v2/orders", body=body).get("result"))
        warnings = []
        if o.get("client_order_id") not in (None, client_order_id):
            warnings.append("exchange echoed a different client_order_id")
        if o.get("size") not in (None, size):
            warnings.append(f"exchange echoed size {o.get('size')}, asked {size}")
        if reduce_only and o.get("reduce_only") not in (None, True, "true"):
            warnings.append("asked reduce_only but the exchange echo does not show it")
        if post_only and o.get("post_only") not in (None, True, "true"):
            warnings.append("asked post_only but the exchange echo does not show it")
        o["warnings"] = warnings
        return o

    def edit_order(self, order_id, product_id, size, limit_price=None):
        """PUT /v2/orders (resize). size is the TOTAL size after the edit (docs: 'total size after editing order')."""
        if type(size) is not int or size <= 0:
            raise DeltaError("invalid_order", "size must be a positive integer number of contracts")
        if size > MAX_ORDER_CONTRACTS:
            raise DeltaError("size_cap", f"size {size} exceeds the per-order cap of {MAX_ORDER_CONTRACTS} contracts")
        body = {"id": _pos_int(order_id, "order_id"), "product_id": _pos_int(product_id, "product_id"), "size": size}
        if limit_price is not None:
            body["limit_price"] = _price(limit_price)
        return _order_summary(self._request("PUT", "/v2/orders", body=body).get("result"))

    def cancel_order(self, order_id, product_id):
        """DELETE /v2/orders with body {id, product_id}."""
        body = {"id": _pos_int(order_id, "order_id"), "product_id": _pos_int(product_id, "product_id")}
        return _order_summary(self._request("DELETE", "/v2/orders", body=body).get("result"))


# ---- pure planning (no network) -----------------------------------------------------------------------------------
def client_order_id(base_id, leg):
    """Deterministic client_order_id (<= 32 chars, [A-Za-z0-9_]) from a caller id and a leg name."""
    if not isinstance(base_id, str) or not base_id or leg not in _LEG_TAG:
        raise ValueError("client_order_id needs a non-empty id and a known leg")
    digest = hashlib.sha256(f"{base_id}|{leg}".encode("utf-8")).hexdigest()[:12]
    prefix = re.sub(r"[^A-Za-z0-9]", "", base_id)[:14]
    return f"sn_{prefix}_{_LEG_TAG[leg]}_{digest}"


def _intent(leg, lots, symbol, base_id, action):
    return {"leg": leg, "action": action, "symbol": symbol, "side": "buy" if lots > 0 else "sell", "size": abs(lots),
            "signed_lots": lots, "order_type": "market_order", "limit_price": None,
            "reduce_only": leg == "reduce_only", "client_order_id": client_order_id(base_id, leg)}


def plan_from_receipt(receipt, symbol="BTCUSD"):
    """Map a gate.decide() receipt to order intents (1 lot = 1 contract). Pure; fails closed.

    action: "place"  - everything requested goes through;
            "resize" - fewer lots than requested (decision partial, or a strategy-clipped exit): see requested/placed;
            "block"  - blocked / hold / rejected / malformed or inconsistent receipt: orders == [], reason says why;
            "none"   - no_order, or a duplicate receipt (already decided; no new order).
    Orders: reduce-only leg first (allowed_reduce_only), then the opening leg (allowed_opening)."""
    def out(action, reason, orders=(), **kw):
        r = receipt if isinstance(receipt, dict) else {}
        return {"action": action, "decision": r.get("decision"), "receipt_id": r.get("id"), "symbol": symbol,
                "orders": list(orders), "reason": reason, **kw}

    if not isinstance(receipt, dict) or receipt.get("decision") not in DECISIONS:
        return out("block", "unrecognized receipt: nothing planned")
    d = receipt["decision"]
    if d in ("blocked", "hold", "rejected"):
        return out("block", receipt.get("reason") or f"decision {d}: nothing sent")
    if receipt.get("duplicate"):
        return out("none", "repeat of an already decided alert: no new order")
    if d == "no_order":
        return out("none", receipt.get("reason") or "no order needed")
    rid, req = receipt.get("id"), receipt.get("requested")
    red, opn = receipt.get("allowed_reduce_only", 0), receipt.get("allowed_opening", 0)
    if receipt.get("symbol", symbol) != symbol:
        return out("block", f"receipt symbol {receipt.get('symbol')!r} is not {symbol}")
    if not (isinstance(rid, str) and rid) or any(type(x) is not int for x in (req, red, opn)) or req == 0:
        return out("block", "inconsistent receipt (id / requested / allowed lots): nothing planned")
    if any(x and (x > 0) != (req > 0) for x in (red, opn)) or abs(red) + abs(opn) > abs(req):
        return out("block", "inconsistent receipt (legs disagree with the request): nothing planned")
    over = [abs(x) for x in (red, opn) if abs(x) > MAX_ORDER_CONTRACTS]
    if over:
        return out("block", f"leg of {over[0]} contracts exceeds the per-order cap of {MAX_ORDER_CONTRACTS}: "
                            "not planned (split it manually)")
    placed = red + opn
    if placed == 0:
        return out("none", "receipt allows no lots: no order")
    action = "place" if d == "allowed" and placed == req else "resize"
    orders = [_intent(leg, lots, symbol, rid, action) for leg, lots in (("reduce_only", red), ("opening", opn)) if lots]
    kw = {"requested": req, "placed": placed, "blocked": receipt.get("blocked", 0)}
    if action == "resize":
        kw["resize"] = f"requested {req:+d} lots, placing {placed:+d} ({abs(req - placed)} not sent)"
    return out(action, receipt.get("reason") or "within policy", orders, **kw)


def _dec(x, name):
    if isinstance(x, bool) or not isinstance(x, (int, float, str, Decimal)):
        raise ValueError(f"{name} must be a number")
    try:
        d = Decimal(str(x).strip())
    except InvalidOperation:
        raise ValueError(f"{name} must be a number") from None
    if not d.is_finite():
        raise ValueError(f"{name} must be finite")
    return d


def hedge_plan(net_delta_btc, contract_value_btc, max_contracts, symbol="BTCUSD", hedge_id=None):
    """Perpetual order offsetting an options book's net BTC delta (sell when delta > 0). Pure.

    Contracts = round_half_away(|delta| / contract_value), capped at min(max_contracts, MAX_ORDER_CONTRACTS).
    Returns no order when the rounded size is 0. residual_delta_btc = delta left after the hedge fills.
    hedge_id: caller-supplied id for the client_order_id (pass a unique one per hedge, e.g. the snapshot time);
    if omitted it is derived from the inputs, so an identical repeat is detected as a duplicate."""
    delta, cv = _dec(net_delta_btc, "net_delta_btc"), _dec(contract_value_btc, "contract_value_btc")
    if cv <= 0:
        raise ValueError("contract_value_btc must be > 0")
    if type(max_contracts) is not int or max_contracts < 0:
        raise ValueError("max_contracts must be a non-negative integer")
    cap = min(max_contracts, MAX_ORDER_CONTRACTS)
    exact = -delta / cv                                    # signed contracts to trade (+ buy, - sell)
    n = int(exact.to_integral_value(rounding=ROUND_HALF_UP))
    capped = abs(n) > cap
    if capped:
        n = cap if n > 0 else -cap
    residual = delta + n * cv
    hid = hedge_id if hedge_id is not None else f"hedge_{delta}_{cv}_{max_contracts}"
    base = {"symbol": symbol, "net_delta_btc": float(delta), "contract_value_btc": float(cv),
            "contracts_exact": float(exact), "contracts": n, "cap": cap, "capped": capped,
            "residual_delta_btc": float(residual)}
    if n == 0:
        why = "max_contracts is 0" if cap == 0 and exact != 0 else "net delta is under half a contract"
        return {"action": "none", "orders": [], "reason": f"{why}: no hedge order", **base}
    action = "resize" if capped else "place"
    reason = (f"capped at {cap} contracts; {float(residual):+.6f} BTC delta stays unhedged" if capped
              else f"offsets {float(delta):+.6f} BTC delta; residual {float(residual):+.6f} BTC")
    return {"action": action, "orders": [_intent("hedge", n, symbol, hid, action)], "reason": reason, **base}


def _leg_done(intent, res):
    """A non-final leg must come back filled before the next leg goes (fail safe: otherwise hold the rest)."""
    state, unfilled = res.get("state"), res.get("unfilled_size")
    if state != "closed":
        return f"{intent['leg']} leg came back state={state!r}, not filled"
    if isinstance(unfilled, (int, float)) and not isinstance(unfilled, bool) and unfilled > 0:
        return f"{intent['leg']} leg left {unfilled} contracts unfilled"
    return None


def execute(client, intents):
    """Send confirmed intents (a list, or a plan dict with "orders") in order via client.place_order.

    Validates every intent first (nothing is sent if any is invalid). Stops at the first failed leg: later legs are
    reported "not_sent". A non-final leg must come back filled (state closed, nothing unfilled) or the rest are held.
    Never raises for an order failure; returns {"ok", "sent", "stopped_at", "results": [...]}."""
    if isinstance(intents, dict):
        intents = intents.get("orders") or []
    intents = list(intents or [])
    results, scrub = [], getattr(client, "_scrub", lambda t, extra=(): str(t))

    def row(it, status, **kw):
        it = it if isinstance(it, dict) else {}
        return {"leg": it.get("leg"), "client_order_id": it.get("client_order_id"), "side": it.get("side"),
                "size": it.get("size"), "reduce_only": it.get("reduce_only"), "status": status, **kw}

    bad, cids = None, set()
    for i, it in enumerate(intents):
        try:
            if not isinstance(it, dict):
                raise DeltaError("invalid_order", "intent is not a dict")
            validate_order(it.get("symbol"), it.get("side"), it.get("size"), it.get("order_type"),
                           it.get("limit_price"), it.get("reduce_only", False), it.get("client_order_id"))
            if it["client_order_id"] in cids:
                raise DeltaError("invalid_order", "client_order_id repeated within the batch")
            cids.add(it["client_order_id"])
        except DeltaError as e:
            bad = (i, e)
            break
    if bad:
        for i, it in enumerate(intents):
            results.append(row(it, "error", error=bad[1].to_dict()) if i == bad[0] else
                           row(it, "not_sent", reason=f"intent {bad[0] + 1} is invalid; nothing was sent"))
        return {"ok": False, "sent": 0, "stopped_at": bad[0], "results": results}

    stop, sent = None, 0
    for i, it in enumerate(intents):
        if stop is not None:
            results.append(row(it, "not_sent", reason=f"leg {stop + 1} did not complete; this leg was not sent"))
            continue
        try:
            o = client.place_order(it["symbol"], it["side"], it["size"], it["order_type"], it.get("limit_price"),
                                   it.get("reduce_only", False), it["client_order_id"])
        except DeltaError as e:
            results.append(row(it, "error", error=e.to_dict()))
            stop = i
            continue
        except Exception as e:                            # never lose earlier legs' results to an unexpected error
            results.append(row(it, "error", error={"code": "unexpected", "message": scrub(f"{type(e).__name__}: {e}")[:300],
                                                   "http_status": None, "context": None}))
            stop = i
            continue
        sent += 1
        r = row(it, "sent", order_id=o.get("id"), state=o.get("state"), filled_size=None, unfilled_size=o.get("unfilled_size"),
                average_fill_price=o.get("average_fill_price"), warnings=o.get("warnings", []))
        if isinstance(o.get("size"), int) and isinstance(o.get("unfilled_size"), int):
            r["filled_size"] = o["size"] - o["unfilled_size"]
        if i < len(intents) - 1:
            why = _leg_done(it, o)
            if why:
                r["reason"] = why + "; later legs held"
                stop = i
        results.append(r)
    return {"ok": stop is None, "sent": sent, "stopped_at": stop, "results": results}
