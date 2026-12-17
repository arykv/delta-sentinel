"""A small local stand-in for Delta India's testnet REST API, for tests only (127.0.0.1, fake test credentials).

It checks every signed request exactly as Delta documents it (hex HMAC-SHA256 of method + timestamp + path +
query string + body) and keeps one BTCUSD perpetual account: market orders fill at once, limit orders rest.
"""
import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

TEST_KEY, TEST_SECRET = "TESTKEY_mock_0001", "TESTSECRET_mock_not_real"
PRODUCT = {"id": 84, "symbol": "BTCUSD", "contract_value": "0.001", "tick_size": "0.5", "state": "live"}


class MockDelta:
    def __init__(self, mark=90000.0):
        self.mark, self.position, self.orders, self.next_id, self.log = mark, 0, {}, 1000, []
        self.lock = threading.Lock()
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, obj, code=200):
                b = json.dumps(obj).encode()
                self.send_response(code); self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def _handle(self, method):
                u = urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
                public = method == "GET" and (u.path.startswith("/v2/products/") or u.path.startswith("/v2/tickers/"))
                if not public:
                    ts, sig = self.headers.get("timestamp", ""), self.headers.get("signature", "")
                    want = hmac.new(TEST_SECRET.encode(), (method + ts + u.path + (("?" + u.query) if u.query else "") + body).encode(),
                                    hashlib.sha256).hexdigest()
                    if self.headers.get("api-key") != TEST_KEY or not hmac.compare_digest(sig, want):
                        return self._send({"success": False, "error": {"code": "SignatureMismatch"}}, 401)
                with mock.lock:
                    mock.log.append((method, u.path, u.query, body))
                    return self._send(mock.route(method, u.path, parse_qs(u.query), json.loads(body) if body else {}))

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PUT(self):
                self._handle("PUT")

            def do_DELETE(self):
                self._handle("DELETE")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()

    def route(self, method, path, q, b):
        ok = lambda r: {"success": True, "result": r}
        if path == "/v2/products/BTCUSD":
            return ok(PRODUCT)
        if path == "/v2/tickers/BTCUSD":
            return ok({"symbol": "BTCUSD", "mark_price": str(self.mark)})
        if path == "/v2/positions":
            return ok({"size": self.position, "entry_price": str(self.mark)})
        if path == "/v2/wallet/balances":
            return {"success": True, "result": [{"asset_symbol": "USD", "balance": "100", "available_balance": "100"},
                                                {"asset_symbol": "BTC", "balance": "0", "available_balance": "0"}],
                    "meta": {"net_equity": "100"}}
        if path == "/v2/orders" and method == "GET":
            return ok([o for o in self.orders.values() if o["state"] == "open"])
        if path == "/v2/orders" and method == "POST":
            self.next_id += 1
            o = {"id": self.next_id, "client_order_id": b.get("client_order_id"), "product_id": 84, "product_symbol": "BTCUSD",
                 "side": b["side"], "size": b["size"], "order_type": b["order_type"], "limit_price": b.get("limit_price"),
                 "reduce_only": b.get("reduce_only", False), "state": "open", "unfilled_size": b["size"]}
            if b["order_type"] == "market_order":
                self.position += b["size"] if b["side"] == "buy" else -b["size"]
                o.update(state="closed", unfilled_size=0, average_fill_price=str(self.mark))
            self.orders[o["id"]] = o
            return ok(o)
        if path == "/v2/orders" and method in ("PUT", "DELETE"):
            o = self.orders.get(b.get("id"))
            if not o or o["state"] != "open":
                return {"success": False, "error": {"code": "open_order_not_found"}}
            if method == "PUT":
                o.update(size=b["size"], unfilled_size=b["size"])
            else:
                o["state"] = "cancelled"
            return ok(o)
        return {"success": False, "error": {"code": "not_found", "path": path}}
