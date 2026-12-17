"""delta_testnet.py: signing, testnet-only base URL, secret hygiene, a local signature-checking mock, caps, planning.

No real exchange is contacted. Authenticated behaviour runs against a mock HTTP server on 127.0.0.1 (random port) or a
stub session. All keys below are FAKE TEST VALUES.

Run: .venv/bin/python -m unittest discover -s tests -v
"""
import hashlib
import hmac
import json
import os
import socket
import sys
import tempfile
import threading
import traceback
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import delta_testnet as dt  # noqa: E402
import gate  # noqa: E402

TEST_KEY = "TESTKEY_abcd1234"                              # fake test value
TEST_SECRET = "TESTSECRET_fake_only_7f3a9c2e5b1d"          # fake test value
FIXED_TS = 1700000000


def expected_sig(secret, method, ts, path_with_query, body):
    """Independent HMAC (not dt.sign) used by the mock to verify every signed request."""
    return hmac.new(secret.encode(), f"{method}{ts}{path_with_query}{body}".encode(), hashlib.sha256).hexdigest()


class MockDelta:
    """Tiny Delta look-alike: verifies api-key/timestamp/signature on signed calls, replays canned envelopes."""

    def __init__(self, key=TEST_KEY, secret=TEST_SECRET):
        self.key, self.secret, self.requests, self.routes = key, secret, [], {}
        mock_ = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode() if n else ""
                h = {k.lower(): v for k, v in self.headers.items()}
                rec = {"method": self.command, "path": self.path, "body": body, "headers": h,
                       "json": json.loads(body) if body else None, "signed": "api-key" in h, "sig_ok": None}
                if rec["signed"]:
                    exp = expected_sig(mock_.secret, self.command, h.get("timestamp", ""), self.path, body)
                    rec["sig_ok"] = hmac.compare_digest(exp, h.get("signature", "")) and h["api-key"] == mock_.key
                mock_.requests.append(rec)
                if rec["signed"] and not rec["sig_ok"]:
                    return self._send(401, {"success": False, "error": {"code": "Signature Mismatch"}})
                queue = mock_.routes.get((self.command, self.path.split("?", 1)[0]))
                if not queue:
                    return self._send(404, {"success": False, "error": {"code": "not_found"}})
                r = queue.pop(0) if len(queue) > 1 else queue[0]
                r = r(rec) if callable(r) else r
                self._send(*r)

            def _send(self, status, payload, headers=None):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _do

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def route(self, method, path, *responses):
        self.routes[(method, path)] = list(responses)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


def order(id=1001, size=3, side="sell", state="closed", unfilled=0, reduce_only=False, cid="x", **kw):
    o = {"id": id, "size": size, "unfilled_size": unfilled, "side": side, "order_type": "market_order",
         "state": state, "reduce_only": reduce_only, "client_order_id": cid, "product_id": 84,
         "product_symbol": "BTCUSD", "average_fill_price": "43000.0"}
    o.update(kw)
    return {"success": True, "result": o}


def echo_order(rec, state="closed", id=1001):
    """Echo the posted order back like the exchange would."""
    b = rec["json"]
    return 200, order(id=id, size=b["size"], side=b["side"], state=state, reduce_only=b["reduce_only"],
                      cid=b["client_order_id"])


class StubResp:
    def __init__(self, status, payload, headers=None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class StubSession:
    """Records calls; replays outcomes (an Exception is raised, a StubResp returned)."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if not self.outcomes:
            raise AssertionError("unexpected network call")
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return o


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def assert_no_secret(tc, text, extra=()):
    for s in (TEST_KEY, TEST_SECRET, *extra):
        tc.assertNotIn(s, text)


# ----------------------------------------------------------------------------------------------------------------
class Signing(unittest.TestCase):
    def test_docs_example_vector(self):
        # docs.txt ("Signing a Message"): secret 7b6f...228f, timestamp 1542110948, query ?product_id=1&state=open,
        # printed signature ad767fea...e3db. That value reproduces with path "/orders"; the docs' echo line shows
        # "/v2/orders", which gives 4e38dda3... instead (the printed sample predates the /v2 prefix).
        secret = "7b6f39dcf660ec1c7c664f612c60410a2bd0c258416b498bf0311f94228f"
        self.assertEqual(dt.sign(secret, "GET", 1542110948, "/orders", "?product_id=1&state=open", ""),
                         "ad767fead0bdbe91ba1e4feb142079245fecd66aa5e47a70b40ba1a4c9b4e3db")
        self.assertEqual(dt.sign(secret, "GET", "1542110948", "/v2/orders", "?product_id=1&state=open"),
                         "4e38dda3e6477092f360ba70399266d8145630b22bcc34c0ec7f804d5746877a")

    def test_concatenation_order_with_payload(self):
        body = '{"order_type":"limit_order","size":3,"side":"buy","limit_price":"0.0005","product_id":16}'
        self.assertEqual(dt.sign(TEST_SECRET, "POST", 1542110948, "/v2/orders", "", body),
                         expected_sig(TEST_SECRET, "POST", 1542110948, "/v2/orders", body))


class BaseUrlPolicy(unittest.TestCase):
    REFUSED = ["https://api.india.delta.exchange", "https://api.india.delta.exchange/", "https://api.delta.exchange",
               "http://api.india.delta.exchange", "https://cdn-ind.testnet.deltaex.org.evil.example",
               "https://evil.example/cdn-ind.testnet.deltaex.org", "http://127.0.0.1@api.delta.exchange",
               "http://user:pw@127.0.0.1:8080", "http://127.0.0.1:8080/v2", "ftp://127.0.0.1", "http://10.0.0.1",
               "http://127.0.0.1:99999", "", None]

    def test_production_and_global_refused_at_construction(self):
        for url in self.REFUSED:
            with self.subTest(url=url), self.assertRaises(dt.DeltaError) as cm:
                dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url=url, session=StubSession())
            self.assertEqual(cm.exception.code, "refused_base_url")
            if url:
                self.assertNotIn("pw", str(cm.exception))

    def test_testnet_and_local_allowed(self):
        c = dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url="https://cdn-ind.testnet.deltaex.org/", session=StubSession())
        self.assertEqual(c.base_url, dt.TESTNET_BASE)
        self.assertEqual(c.status()["mode"], "testnet")
        for url in ("http://127.0.0.1:8080", "http://localhost:1"):
            self.assertEqual(dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url=url, session=StubSession()).base_url, url)

    def test_authenticated_call_refused_if_base_url_mutated_to_production(self):
        for url in ("https://api.india.delta.exchange", "https://api.delta.exchange"):
            stub = StubSession()
            c = dt.TestnetClient(TEST_KEY, TEST_SECRET, session=stub)
            c.base_url = url
            calls = [lambda: c.positions(84), lambda: c.wallet_balances(), lambda: c.open_orders(84),
                     lambda: c.place_order("BTCUSD", "buy", 1, "market_order", client_order_id="t1"),
                     lambda: c.edit_order(1, 84, 1), lambda: c.cancel_order(1, 84), lambda: c.product("BTCUSD")]
            for call in calls:
                with self.subTest(url=url), self.assertRaises(dt.DeltaError) as cm:
                    call()
                self.assertEqual(cm.exception.code, "refused_base_url")
            self.assertEqual(stub.calls, [])               # nothing left the process

    def test_signed_call_goes_to_testnet_host(self):
        stub = StubSession(StubResp(200, {"success": True, "result": {"size": 0, "entry_price": None}}))
        c = dt.TestnetClient(TEST_KEY, TEST_SECRET, session=stub, clock=lambda: FIXED_TS)
        self.assertEqual(c.positions(84), {"size": 0, "entry_price": None})
        method, url, kw = stub.calls[0]
        self.assertEqual((method, url), ("GET", "https://cdn-ind.testnet.deltaex.org/v2/positions?product_id=84"))
        self.assertEqual(kw["timeout"], 10.0)
        self.assertIs(kw["allow_redirects"], False)
        self.assertEqual(kw["headers"]["signature"],
                         expected_sig(TEST_SECRET, "GET", FIXED_TS, "/v2/positions?product_id=84", ""))


class Secrets(unittest.TestCase):
    def setUp(self):
        self.m = MockDelta()
        self.c = dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url=self.m.url, timeout=2)

    def tearDown(self):
        self.m.close()

    def test_status_repr_vars(self):
        s = self.c.status()
        self.assertEqual((s["configured"], s["key_last4"]), (True, "1234"))
        for text in (json.dumps(s), repr(self.c), str(self.c), repr(vars(self.c))):
            assert_no_secret(self, text)
        with self.assertRaises(TypeError):
            json.dumps(vars(self.c), default=None)

    def test_env_vars_and_not_configured(self):
        with mock.patch.dict(os.environ, {dt.ENV_KEY: TEST_KEY, dt.ENV_SECRET: TEST_SECRET}):
            c = dt.TestnetClient(base_url=self.m.url)
        self.assertTrue(c.configured())
        self.assertEqual(c.status()["key_last4"], "1234")
        env = {k: v for k, v in os.environ.items() if k not in (dt.ENV_KEY, dt.ENV_SECRET)}
        with mock.patch.dict(os.environ, env, clear=True):
            c = dt.TestnetClient(base_url=self.m.url)
        self.assertFalse(c.configured())
        self.assertEqual(c.status()["key_last4"], None)
        with self.assertRaises(dt.DeltaError) as cm:
            c.positions(84)
        self.assertEqual(cm.exception.code, "not_configured")
        self.assertEqual(self.m.requests, [])

    def _check_error(self, e, extra=()):
        tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
        for text in (str(e), repr(e), json.dumps(e.to_dict()), tb, repr(e.args)):
            assert_no_secret(self, text, extra)
        self.assertIsNone(e.__cause__)
        self.assertIsNone(e.__context__)

    def test_exchange_echoing_headers_is_scrubbed(self):
        def echo(rec):
            h = rec["headers"]
            return 400, {"success": False, "error": {"code": "bad_request", "message": f"key={h['api-key']} sig={h['signature']}",
                                                     "context": {"sig": h["signature"], "key": h["api-key"]}}}
        self.m.route("GET", "/v2/positions", echo)
        with self.assertRaises(dt.DeltaError) as cm:
            self.c.positions(84)
        sig = self.m.requests[0]["headers"]["signature"]
        self._check_error(cm.exception, extra=(sig,))
        self.assertIn("[redacted]", cm.exception.message)

    def test_signature_mismatch_error_has_no_secret(self):
        wrong = dt.TestnetClient(TEST_KEY, "TESTSECRET_wrong_value_000", base_url=self.m.url)
        with self.assertRaises(dt.DeltaError) as cm:
            wrong.wallet_balances()
        self.assertEqual((cm.exception.code, cm.exception.http_status), ("Signature Mismatch", 401))
        self._check_error(cm.exception, extra=("TESTSECRET_wrong_value_000",))

    def test_network_errors_have_no_secret(self):
        c = dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url=f"http://127.0.0.1:{closed_port()}", timeout=2)
        with self.assertRaises(dt.DeltaError) as cm:
            c.positions(84)
        self.assertEqual(cm.exception.code, "network_error")
        self._check_error(cm.exception)
        with self.assertRaises(dt.DeltaError) as cm:
            c.place_order("BTCUSD", "buy", 1, "market_order", client_order_id="net1")
        self.assertEqual(cm.exception.code, "outcome_unknown")
        self._check_error(cm.exception)


class SignedCallsAgainstMock(unittest.TestCase):
    def setUp(self):
        self.m = MockDelta()
        self.c = dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url=self.m.url, clock=lambda: FIXED_TS, timeout=2)

    def tearDown(self):
        self.m.close()

    def test_every_signed_call_verifies(self):
        m = self.m
        m.route("GET", "/v2/positions", (200, {"success": True, "result": {"size": 3, "entry_price": "43000"}}))
        m.route("GET", "/v2/orders", (200, {"success": True, "result": [order(state="open")["result"]]}))
        m.route("GET", "/v2/wallet/balances", (200, {"success": True, "meta": {"net_equity": "1000"},
                                                     "result": [{"asset_symbol": "USD", "balance": "1000"}]}))
        m.route("POST", "/v2/orders", echo_order, lambda r: echo_order(r, state="open", id=1002))
        m.route("PUT", "/v2/orders", (200, order(id=1002, size=2, state="open")))
        m.route("DELETE", "/v2/orders", (200, order(id=1002, size=2, state="cancelled")))

        self.assertEqual(self.c.positions(84)["size"], 3)
        self.assertEqual(self.c.open_orders(84)[0]["state"], "open")
        self.assertEqual(self.c.wallet_balances()["net_equity"], "1000")
        o = self.c.place_order("BTCUSD", "sell", 3, "market_order", reduce_only=True, client_order_id="sn_test_r")
        self.assertEqual((o["id"], o["state"], o["warnings"]), (1001, "closed", []))
        o = self.c.place_order(84, "buy", 2, "limit_order", limit_price=42000.5, client_order_id="sn_test_o")
        self.assertEqual(o["id"], 1002)
        self.assertEqual(self.c.edit_order(1002, 84, 2, limit_price="42100")["size"], 2)
        self.assertEqual(self.c.cancel_order(1002, 84)["state"], "cancelled")

        reqs = m.requests
        self.assertEqual(len(reqs), 7)
        for r in reqs:
            self.assertTrue(r["sig_ok"], r["path"])
            self.assertEqual(r["headers"]["timestamp"], str(FIXED_TS))
            self.assertEqual(r["headers"]["content-type"], "application/json")
            self.assertIn("python-", r["headers"]["user-agent"])
        self.assertEqual([(r["method"], r["path"]) for r in reqs], [
            ("GET", "/v2/positions?product_id=84"), ("GET", "/v2/orders?product_ids=84&states=open,pending"),
            ("GET", "/v2/wallet/balances"), ("POST", "/v2/orders"), ("POST", "/v2/orders"), ("PUT", "/v2/orders"),
            ("DELETE", "/v2/orders")])
        self.assertEqual(reqs[3]["json"], {"product_symbol": "BTCUSD", "size": 3, "side": "sell",
                                           "order_type": "market_order", "reduce_only": True,
                                           "client_order_id": "sn_test_r"})
        self.assertEqual(reqs[4]["json"], {"product_id": 84, "size": 2, "side": "buy", "order_type": "limit_order",
                                           "limit_price": "42000.5", "reduce_only": False,
                                           "client_order_id": "sn_test_o"})
        self.assertEqual(reqs[5]["json"], {"id": 1002, "product_id": 84, "size": 2, "limit_price": "42100"})
        self.assertEqual(reqs[6]["json"], {"id": 1002, "product_id": 84})

    def test_public_calls_carry_no_credentials(self):
        self.m.route("GET", "/v2/products/BTCUSD", (200, {"success": True, "result": {"id": 84, "contract_value": "0.001"}}))
        self.m.route("GET", "/v2/tickers/BTCUSD", (200, {"success": True, "result": {"mark_price": "43000.1"}}))
        self.assertEqual(self.c.product("BTCUSD")["id"], 84)
        self.assertEqual(self.c.ticker("BTCUSD")["mark_price"], "43000.1")
        for r in self.m.requests:
            self.assertNotIn("api-key", r["headers"])
            self.assertNotIn("signature", r["headers"])
        with self.assertRaises(dt.DeltaError):
            self.c.product("../v2/orders")

    def test_exchange_errors_become_delta_error(self):
        self.m.route("POST", "/v2/orders", (400, {"success": False, "error": {
            "code": "insufficient_margin", "context": {"additional_margin_required": "0.121"}}}))
        with self.assertRaises(dt.DeltaError) as cm:
            self.c.place_order("BTCUSD", "buy", 1, "market_order", client_order_id="e1")
        e = cm.exception
        self.assertEqual((e.code, e.http_status, e.context), ("insufficient_margin", 400, {"additional_margin_required": "0.121"}))
        self.m.route("GET", "/v2/positions", (429, {"success": False}, {"X-RATE-LIMIT-RESET": "1500"}))
        with self.assertRaises(dt.DeltaError) as cm:
            self.c.positions(84)
        self.assertEqual((cm.exception.code, cm.exception.context), ("rate_limited", {"retry_after_ms": "1500"}))

    def test_caps_and_validation_refuse_before_network(self):
        bad = [dict(size=51), dict(size=0), dict(size=-1), dict(size=True), dict(size=1.5), dict(size="3"),
               dict(order_type="stop_market_order"), dict(side="long"), dict(order_type="limit_order"),
               dict(limit_price=43000), dict(client_order_id=None), dict(client_order_id="x" * 33),
               dict(client_order_id="has space"), dict(reduce_only="yes"), dict(product=True), dict(product=0),
               dict(order_type="limit_order", limit_price=-1), dict(order_type="limit_order", limit_price="nan")]
        for kw in bad:
            args = dict(product="BTCUSD", side="buy", size=1, order_type="market_order", client_order_id="v1")
            args.update(kw)
            with self.subTest(kw=kw), self.assertRaises(dt.DeltaError) as cm:
                self.c.place_order(**args)
            if kw == dict(size=51):
                self.assertEqual(cm.exception.code, "size_cap")
        for kw in (dict(size=51), dict(size=0), dict(order_id=0), dict(product_id="84")):
            args = dict(order_id=1, product_id=84, size=1)
            args.update(kw)
            with self.subTest(edit=kw), self.assertRaises(dt.DeltaError):
                self.c.edit_order(**args)
        self.assertEqual(self.m.requests, [])

    def test_post_only_limit_order_sends_the_flag(self):
        self.m.route("POST", "/v2/orders", lambda r: (200, order(id=1003, size=r["json"]["size"], side="sell",
                                                                  state="open", cid=r["json"]["client_order_id"],
                                                                  order_type="limit_order", post_only=True)))
        o = self.c.place_order(84, "sell", 5, "limit_order", limit_price="1234.5", client_order_id="snt_po1",
                               post_only=True)
        self.assertEqual((o["id"], o["state"], o["post_only"], o["warnings"]), (1003, "open", True, []))
        r = self.m.requests[0]
        self.assertTrue(r["sig_ok"])                           # the flag is inside the signed body
        self.assertEqual(r["json"], {"product_id": 84, "size": 5, "side": "sell", "order_type": "limit_order",
                                     "limit_price": "1234.5", "reduce_only": False, "post_only": True,
                                     "client_order_id": "snt_po1"})
        self.assertNotIn("post_only", dt.validate_order(84, "sell", 5, "limit_order", "1234.5",
                                                        client_order_id="snt_po2"))      # default: field not sent

    def test_post_only_refused_on_market_orders_and_non_bool(self):
        for kw in (dict(order_type="market_order", post_only=True),
                   dict(order_type="limit_order", limit_price="100", post_only="true"),
                   dict(order_type="limit_order", limit_price="100", post_only=1)):
            args = dict(product=84, side="sell", size=1, client_order_id="snt_po3")
            args.update(kw)
            with self.subTest(kw=kw), self.assertRaises(dt.DeltaError) as cm:
                self.c.place_order(**args)
            self.assertEqual(cm.exception.code, "invalid_order")
        self.assertEqual(self.m.requests, [])

    def test_same_client_order_id_never_sent_twice(self):
        self.m.route("POST", "/v2/orders", echo_order)
        self.c.place_order("BTCUSD", "buy", 1, "market_order", client_order_id="dup1")
        with self.assertRaises(dt.DeltaError) as cm:
            self.c.place_order("BTCUSD", "buy", 1, "market_order", client_order_id="dup1")
        self.assertEqual(cm.exception.code, "duplicate_client_order_id")
        self.assertEqual(len(self.m.requests), 1)


class RetryPolicy(unittest.TestCase):
    def client(self, *outcomes):
        stub = StubSession(*outcomes)
        return dt.TestnetClient(TEST_KEY, TEST_SECRET, session=stub, clock=lambda: FIXED_TS), stub

    def test_get_retries_once_on_connection_error(self):
        c, stub = self.client(requests.ConnectionError("down"), StubResp(200, {"success": True, "result": {"size": 1}}))
        self.assertEqual(c.positions(84), {"size": 1})
        self.assertEqual(len(stub.calls), 2)
        c, stub = self.client(requests.ConnectionError("down"), requests.ConnectionError("still down"))
        with self.assertRaises(dt.DeltaError) as cm:
            c.positions(84)
        self.assertEqual((cm.exception.code, len(stub.calls)), ("network_error", 2))
        c, stub = self.client(requests.ReadTimeout("slow"))
        with self.assertRaises(dt.DeltaError):
            c.positions(84)
        self.assertEqual(len(stub.calls), 1)

    def test_writes_are_never_retried(self):
        for name, call in (("post", lambda c: c.place_order("BTCUSD", "buy", 1, "market_order", client_order_id="w1")),
                           ("put", lambda c: c.edit_order(5, 84, 2)), ("delete", lambda c: c.cancel_order(5, 84))):
            for exc in (requests.ConnectionError("reset"), requests.ReadTimeout("slow")):
                c, stub = self.client(exc, StubResp(200, order()))
                with self.subTest(name=name, exc=type(exc).__name__), self.assertRaises(dt.DeltaError) as cm:
                    call(c)
                self.assertEqual((cm.exception.code, len(stub.calls)), ("outcome_unknown", 1))
                if name == "post":
                    with self.assertRaises(dt.DeltaError) as cm2:
                        call(c)                            # a resend of the same client_order_id is refused locally
                    self.assertEqual((cm2.exception.code, len(stub.calls)), ("duplicate_client_order_id", 1))

    def test_redirect_not_followed(self):
        c, stub = self.client(StubResp(302, {}, {"Location": "https://api.india.delta.exchange/v2/positions"}))
        with self.assertRaises(dt.DeltaError) as cm:
            c.positions(84)
        self.assertEqual(cm.exception.code, "unexpected_redirect")
        self.assertIs(stub.calls[0][2]["allow_redirects"], False)


# ---- planning -----------------------------------------------------------------------------------------------------
class PlanFromReceipt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = gate.connect(Path(self.tmp.name) / "t.sqlite")

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def decide(self, alert, position=3, budget=1000.0, locked=False):
        gate.reset(self.con, position=position, budget=budget)
        gate.set_locked(self.con, locked)
        return gate.decide(self.con, alert)

    def test_allowed_place(self):
        r = self.decide({"id": "tv-a", "side": "buy", "qty": 2, "symbol": "BTCUSD"})
        self.assertEqual(r["decision"], "allowed")
        p = dt.plan_from_receipt(r)
        self.assertEqual((p["action"], p["requested"], p["placed"]), ("place", 2, 2))
        (o,) = p["orders"]
        self.assertEqual((o["leg"], o["side"], o["size"], o["reduce_only"], o["action"]), ("opening", "buy", 2, False, "place"))
        self.assertEqual(o["client_order_id"], dt.client_order_id("tv-a", "opening"))

    def test_partial_is_resize(self):
        r = self.decide({"id": "tv-p", "side": "sell", "qty": 6, "symbol": "BTCUSD"}, budget=600, locked=True)
        self.assertEqual((r["decision"], r["allowed_reduce_only"], r["blocked"]), ("partial", -3, -3))
        p = dt.plan_from_receipt(r)
        self.assertEqual((p["action"], p["requested"], p["placed"], p["blocked"]), ("resize", -6, -3, -3))
        self.assertIn("requested -6", p["resize"])
        (o,) = p["orders"]
        self.assertEqual((o["leg"], o["side"], o["size"], o["reduce_only"]), ("reduce_only", "sell", 3, True))

    def test_blocked_hold_rejected_give_no_orders(self):
        r = self.decide({"id": "tv-b", "side": "buy", "qty": 2, "symbol": "BTCUSD"}, budget=600, locked=True)
        self.assertEqual(r["decision"], "blocked")
        p = dt.plan_from_receipt(r)
        self.assertEqual((p["action"], p["orders"]), ("block", []))
        self.assertIn("locked", p["reason"])

        gate.reset(self.con)
        self.con.execute("UPDATE state SET working=1 WHERE account='demo'")
        r = gate.decide(self.con, {"id": "tv-h", "side": "sell", "qty": 1, "symbol": "BTCUSD"})
        self.assertEqual(r["decision"], "hold")
        p = dt.plan_from_receipt(r)
        self.assertEqual((p["action"], p["orders"]), ("block", []))
        self.assertTrue(p["reason"])

        r = gate.decide(self.con, {"id": "tv-r", "side": "buy", "qty": 0})
        self.assertEqual(r["decision"], "rejected")
        p = dt.plan_from_receipt(r)
        self.assertEqual((p["action"], p["orders"], p["receipt_id"]), ("block", [], None))

    def test_no_order(self):
        r = self.decide({"id": "s-1", "side": "sell", "qty": 1, "symbol": "BTCUSD", "strategy": "trend",
                         "prev_market_position": "long", "prev_market_position_size": 1,
                         "market_position": "flat", "market_position_size": 0}, position=0)
        self.assertEqual(r["decision"], "no_order")
        p = dt.plan_from_receipt(r)
        self.assertEqual((p["action"], p["orders"]), ("none", []))

    def test_exit_and_open_flip(self):
        r = self.decide({"id": "tv-f", "side": "sell", "qty": 5, "symbol": "BTCUSD"}, position=3)
        self.assertEqual((r["decision"], r["allowed_reduce_only"], r["allowed_opening"]), ("allowed", -3, -2))
        p = dt.plan_from_receipt(r)
        self.assertEqual(p["action"], "place")
        red, opn = p["orders"]
        self.assertEqual((red["leg"], red["side"], red["size"], red["reduce_only"]), ("reduce_only", "sell", 3, True))
        self.assertEqual((opn["leg"], opn["side"], opn["size"], opn["reduce_only"]), ("opening", "sell", 2, False))
        self.assertNotEqual(red["client_order_id"], opn["client_order_id"])
        self.assertEqual(dt.plan_from_receipt(r), p)       # deterministic

    def test_duplicate_receipt_plans_nothing(self):
        alert = {"id": "tv-d", "side": "buy", "qty": 1, "symbol": "BTCUSD"}
        self.decide(alert)
        r2 = gate.decide(self.con, alert)
        self.assertTrue(r2["duplicate"])
        self.assertEqual((dt.plan_from_receipt(r2)["action"], dt.plan_from_receipt(r2)["orders"]), ("none", []))
        r3 = gate.decide(self.con, dict(alert, qty=2))     # same id, different payload: rejected
        self.assertEqual(dt.plan_from_receipt(r3)["action"], "block")

    def test_fails_closed_on_bad_receipts(self):
        base = {"decision": "allowed", "id": "z", "requested": -5, "allowed_reduce_only": -3, "allowed_opening": -2,
                "blocked": 0, "symbol": "BTCUSD"}
        for bad in (dict(base, allowed_reduce_only=3), dict(base, allowed_opening=-4), dict(base, requested="-5"),
                    dict(base, id=None), dict(base, symbol="ETHUSD"), dict(base, decision="maybe"),
                    dict(base, requested=-60, allowed_reduce_only=0, allowed_opening=-60), None, "x"):
            with self.subTest(bad=bad):
                p = dt.plan_from_receipt(bad)
                self.assertEqual((p["action"], p["orders"]), ("block", []))
        clipped = dict(base, requested=-3, allowed_reduce_only=-1, allowed_opening=0)   # strategy-clipped exit
        self.assertEqual(dt.plan_from_receipt(clipped)["action"], "resize")

    def test_client_order_ids(self):
        long_id = "tv:2026-12-16T10:00:00.123." + "x" * 37
        for rid in ("tv-1", long_id, "...", "A" * 64):
            for leg in ("reduce_only", "opening", "hedge"):
                cid = dt.client_order_id(rid, leg)
                self.assertLessEqual(len(cid), 32)
                self.assertRegex(cid, r"^[A-Za-z0-9_]{1,32}$")
                self.assertEqual(cid, dt.client_order_id(rid, leg))
        self.assertNotEqual(dt.client_order_id("tv-1", "opening"), dt.client_order_id("tv1", "opening"))


class HedgePlan(unittest.TestCase):
    def test_rounding_and_residual(self):
        p = dt.hedge_plan(0.0123, 0.001, 50, hedge_id="h1")
        (o,) = p["orders"]
        self.assertEqual((p["action"], o["side"], o["size"], p["contracts"]), ("place", "sell", 12, -12))
        self.assertAlmostEqual(p["residual_delta_btc"], 0.0003, places=12)
        p = dt.hedge_plan(-0.0047, "0.001", 50, hedge_id="h2")
        self.assertEqual((p["orders"][0]["side"], p["orders"][0]["size"]), ("buy", 5))
        self.assertAlmostEqual(p["residual_delta_btc"], 0.0003, places=12)
        self.assertEqual(dt.hedge_plan(0.0005, 0.001, 50)["contracts"], -1)     # half rounds away from zero
        self.assertEqual(dt.hedge_plan(-0.0005, 0.001, 50)["contracts"], 1)
        p = dt.hedge_plan(0.0004, 0.001, 50)
        self.assertEqual((p["action"], p["orders"], p["contracts"]), ("none", [], 0))
        self.assertAlmostEqual(p["residual_delta_btc"], 0.0004, places=12)
        self.assertEqual(dt.hedge_plan(0, 0.001, 50)["orders"], [])

    def test_cap(self):
        p = dt.hedge_plan(0.2, 0.001, 30, hedge_id="h3")
        self.assertEqual((p["action"], p["capped"], p["orders"][0]["size"]), ("resize", True, 30))
        self.assertAlmostEqual(p["residual_delta_btc"], 0.17, places=12)
        self.assertEqual(dt.hedge_plan(-5, 0.001, 500)["orders"][0]["size"], dt.MAX_ORDER_CONTRACTS)
        p = dt.hedge_plan(0.01, 0.001, 0)
        self.assertEqual(p["orders"], [])
        self.assertIn("max_contracts", p["reason"])

    def test_intent_is_valid_and_bad_inputs_raise(self):
        (o,) = dt.hedge_plan(0.0123, 0.001, 50, hedge_id="snap-1")["orders"]
        dt.validate_order(o["symbol"], o["side"], o["size"], o["order_type"], o["limit_price"], o["reduce_only"],
                          o["client_order_id"])
        self.assertEqual(o["client_order_id"], dt.client_order_id("snap-1", "hedge"))
        for args in ((0.01, 0, 50), (0.01, -0.001, 50), ("nan", 0.001, 50), (True, 0.001, 50), (0.01, 0.001, -1),
                     (0.01, 0.001, 2.5), (None, 0.001, 50)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                dt.hedge_plan(*args)


class Execute(unittest.TestCase):
    def setUp(self):
        self.m = MockDelta()
        self.c = dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url=self.m.url, timeout=2)
        self.flip = dt.plan_from_receipt({"decision": "allowed", "id": "tv-f", "symbol": "BTCUSD", "requested": -5,
                                          "allowed_reduce_only": -3, "allowed_opening": -2, "blocked": 0})

    def tearDown(self):
        self.m.close()

    def posts(self):
        return [r for r in self.m.requests if r["method"] == "POST"]

    def test_both_legs_in_order(self):
        self.m.route("POST", "/v2/orders", echo_order, lambda r: echo_order(r, id=1002))
        out = dt.execute(self.c, self.flip)
        self.assertEqual((out["ok"], out["sent"], out["stopped_at"]), (True, 2, None))
        self.assertEqual([(x["status"], x["order_id"], x["filled_size"]) for x in out["results"]],
                         [("sent", 1001, 3), ("sent", 1002, 2)])
        self.assertEqual([(r["json"]["reduce_only"], r["json"]["size"]) for r in self.posts()], [(True, 3), (False, 2)])
        self.assertTrue(all(r["sig_ok"] for r in self.m.requests))

    def test_failed_first_leg_stops_second(self):
        self.m.route("POST", "/v2/orders", (400, {"success": False, "error": {"code": "close_position_insufficient_margin"}}))
        out = dt.execute(self.c, self.flip["orders"])
        self.assertEqual((out["ok"], out["sent"], out["stopped_at"]), (False, 0, 0))
        r1, r2 = out["results"]
        self.assertEqual((r1["status"], r1["error"]["code"]), ("error", "close_position_insufficient_margin"))
        self.assertEqual(r2["status"], "not_sent")
        self.assertIn("not sent", r2["reason"])
        self.assertEqual(len(self.posts()), 1)

    def test_unfilled_first_leg_holds_second(self):
        self.m.route("POST", "/v2/orders", lambda r: echo_order(r, state="cancelled"))
        out = dt.execute(self.c, self.flip)
        self.assertEqual([x["status"] for x in out["results"]], ["sent", "not_sent"])
        self.assertFalse(out["ok"])
        self.assertEqual(len(self.posts()), 1)

    def test_network_failure_first_leg(self):
        c = dt.TestnetClient(TEST_KEY, TEST_SECRET, base_url=f"http://127.0.0.1:{closed_port()}", timeout=2)
        out = dt.execute(c, self.flip)
        self.assertEqual([x["status"] for x in out["results"]], ["error", "not_sent"])
        self.assertEqual(out["results"][0]["error"]["code"], "outcome_unknown")
        assert_no_secret(self, json.dumps(out))

    def test_invalid_intent_sends_nothing(self):
        legs = [dict(o) for o in self.flip["orders"]]
        legs[1]["size"] = 51
        out = dt.execute(self.c, legs)
        self.assertEqual((out["ok"], out["sent"]), (False, 0))
        self.assertEqual([x["status"] for x in out["results"]], ["not_sent", "error"])
        self.assertEqual(out["results"][1]["error"]["code"], "size_cap")
        self.assertEqual(self.m.requests, [])

    def test_blocked_plan_sends_nothing(self):
        out = dt.execute(self.c, dt.plan_from_receipt({"decision": "blocked", "id": "b", "reason": "locked"}))
        self.assertEqual((out["ok"], out["sent"], out["results"]), (True, 0, []))
        self.assertEqual(self.m.requests, [])


if __name__ == "__main__":
    unittest.main()
