"""POST /api/v1/precheck: the pre-trade call an algo platform would make. Same answer as the supervisor, and a
refused request is a BLOCK of new risk (fail closed), never an implicit approve."""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="sentinel-precheck-")
os.environ.setdefault("SENTINEL_STATE_DIR", TMP)
os.environ.setdefault("SENTINEL_DB", os.path.join(TMP, "ledger.sqlite"))
os.environ["SENTINEL_TESTNET_ENV_FILE"] = os.path.join(TMP, "no-such-testnet.env")
os.environ["SENTINEL_GOOGLE_ENV_FILE"] = os.path.join(TMP, "no-such-google.env")
os.environ.pop("DELTA_TESTNET_API_KEY", None); os.environ.pop("DELTA_TESTNET_API_SECRET", None)

import precheck  # noqa: E402
import server  # noqa: E402
import supervisor  # noqa: E402

P = {p["id"]: p for p in json.loads((ROOT / "data/supervisor_presets.json").read_text())}


def req_27oct():
    p = P["admit_27oct"]
    return {"positions": p["positions"], "S0": p["S0"], "t0": p["t0"], "budget": 3000, "order": p["order"]}


class Precheck(unittest.TestCase):
    def test_27oct_reduce_matches_supervisor(self):
        r = precheck.precheck(req_27oct(), now=P["admit_27oct"]["t0"])
        s = supervisor.evaluate(req_27oct(), now=P["admit_27oct"]["t0"])["order"]
        self.assertEqual(r["api"], "sentinel.precheck.v1")
        self.assertEqual((r["decision"], r["allowed_btc"], r["requested_btc"]), ("REDUCE", 0.931, 1.0))
        self.assertEqual(r["allowed_btc"], s["allowed"])
        self.assertLessEqual(r["stress_if_allowed_usd"], r["budget_usd"])
        self.assertGreater(r["stress_if_full_usd"], r["budget_usd"])
        self.assertTrue(r["reason"])

    def test_order_required(self):
        q = req_27oct(); q.pop("order")
        with self.assertRaises(supervisor.Invalid):
            precheck.precheck(q)

    def test_stale_quotes_hold(self):
        q = dict(req_27oct(), quotes_max_age_s=1800)
        r = precheck.precheck(q, now=P["admit_27oct"]["t0"] + 3600)
        self.assertEqual((r["decision"], r["allowed_btc"]), ("HOLD", 0.0))


class PrecheckHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/api/v1/precheck"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close()

    def post(self, body):
        rq = Request(self.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(rq, timeout=20) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def test_http_answer(self):
        code, r = self.post(req_27oct())
        self.assertEqual(code, 200)
        self.assertIn(r["decision"], ("REDUCE", "HOLD"))      # HOLD only if a max quote age were sent; none is here
        self.assertIn("compute_ms", r)

    def test_malformed_is_block(self):
        code, r = self.post({"positions": "nonsense", "order": {"qty": "x"}})
        self.assertEqual(code, 400)
        self.assertEqual((r["decision"], r["allowed_btc"]), ("BLOCK", 0.0))
        code, r = self.post({"positions": []})
        self.assertEqual((code, r["decision"]), (400, "BLOCK"))


if __name__ == "__main__":
    unittest.main()
