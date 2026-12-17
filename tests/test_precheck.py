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

    def test_same_signal_id_replays_and_changed_body_conflicts(self):
        q = dict(req_27oct(), signal_id="bot-a-0001")
        first = precheck.precheck(q, now=P["admit_27oct"]["t0"])
        again = precheck.precheck(dict(q), now=P["admit_27oct"]["t0"])
        self.assertFalse(first["replayed"]); self.assertTrue(again["replayed"])
        self.assertEqual((again["decision"], again["allowed_btc"]), (first["decision"], first["allowed_btc"]))
        bigger = dict(q, order=dict(q["order"], qty=2.0))
        with self.assertRaises(precheck.Conflict):
            precheck.precheck(bigger, now=P["admit_27oct"]["t0"])

    def test_stale_signal_blocked(self):
        import time as _t
        r = precheck.precheck(dict(req_27oct(), signal_ts=_t.time() - 120), now=P["admit_27oct"]["t0"])
        self.assertEqual((r["decision"], r["allowed_btc"]), ("BLOCK", 0.0)); self.assertIn("stale_signal", r["flags"])
        r = precheck.precheck(dict(req_27oct(), signal_ts=_t.time() - 5), now=P["admit_27oct"]["t0"])
        self.assertEqual(r["decision"], "REDUCE")
        with self.assertRaises(supervisor.Invalid):
            precheck.precheck(dict(req_27oct(), signal_ts="soon"))

    def test_full_store_refuses_new_ids_instead_of_evicting(self):
        old = precheck._SEEN_MAX
        try:
            precheck._SEEN.clear(); precheck._SEEN_MAX = 1
            precheck.precheck(dict(req_27oct(), signal_id="keep-1"), now=P["admit_27oct"]["t0"])
            with self.assertRaises(supervisor.Invalid):
                precheck.precheck(dict(req_27oct(), signal_id="flood-2"), now=P["admit_27oct"]["t0"])
            with self.assertRaises(precheck.Conflict):        # the first id is still protected
                precheck.precheck(dict(req_27oct(), signal_id="keep-1", budget=9000), now=P["admit_27oct"]["t0"])
        finally:
            precheck._SEEN_MAX = old; precheck._SEEN.clear()

    def test_zero_size_answers_not_stored(self):
        import time as _t
        precheck._SEEN.clear()
        r = precheck.precheck(dict(req_27oct(), signal_id="stale-1", signal_ts=_t.time() - 120), now=P["admit_27oct"]["t0"])
        self.assertEqual(r["decision"], "BLOCK"); self.assertNotIn("stale-1", precheck._SEEN)

    def test_bad_signal_id_refused(self):
        with self.assertRaises(supervisor.Invalid):
            precheck.precheck(dict(req_27oct(), signal_id=""))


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

    def test_http_conflict_is_409(self):
        q = dict(req_27oct(), signal_id="http-dup-1")
        self.assertEqual(self.post(q)[0], 200)
        code, r = self.post(dict(q, budget=9000))
        self.assertEqual((code, r["decision"], r["allowed_btc"]), (409, "BLOCK", 0.0))

    def test_malformed_is_block(self):
        code, r = self.post({"positions": "nonsense", "order": {"qty": "x"}})
        self.assertEqual(code, 400)
        self.assertEqual((r["decision"], r["allowed_btc"]), ("BLOCK", 0.0))
        code, r = self.post({"positions": []})
        self.assertEqual((code, r["decision"]), (400, "BLOCK"))


if __name__ == "__main__":
    unittest.main()
