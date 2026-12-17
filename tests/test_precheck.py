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


T27 = P["admit_27oct"]["t0"]
# Health readings shaped like server.live_health's answer. Test fixtures, not market readings.
UNLOCKED = {"health": 88.0, "driver": "jump", "watch": 0, "locked": False,
            "lock_rule": "locks below 40; lifts by itself 24 h after the last hour below 40", "bar": 1797364800}
LOCKED = dict(UNLOCKED, health=35.0, locked=True, locked_since=1797361200, unlocks_at=1797361200 + 24 * 3600, low=31.0)


class Counter:
    """A health lookup that counts its calls."""
    def __init__(self, reading=None, exc=None):
        self.n, self.reading, self.exc = 0, reading, exc

    def __call__(self, *a):
        self.n += 1
        if self.exc:
            raise self.exc
        return dict(self.reading)


class HealthLayer(unittest.TestCase):
    def setUp(self):
        precheck._SEEN.clear()

    def test_locked_health_blocks_entry(self):
        r = precheck.precheck(req_27oct(), now=T27, health=LOCKED)
        self.assertEqual((r["decision"], r["allowed_btc"]), ("BLOCK", 0.0))
        self.assertEqual(r["reasons"][0], "MARKET_HEALTH_LOCK")
        self.assertIn("OVER_BUDGET", r["reasons"])                     # the budget rule alone would also cut it
        self.assertEqual((r["decision_if_unlocked"], r["allowed_if_unlocked"]), ("REDUCE", 0.931))
        self.assertEqual(r["layers"]["market_health_lock"], "checked")
        self.assertEqual(r["layers"]["ai_trade_quality"], "not in v1")
        self.assertTrue(r["market_health"]["locked"])
        self.assertEqual(r["market_health"]["unlocks_at"], LOCKED["unlocks_at"])
        self.assertEqual(r["stress_if_allowed_usd"], r["stress_before_usd"])
        self.assertTrue(r["reason"].startswith("Market-health lock is on"))
        self.assertNotIn("hedge", r)                                    # nothing new may be sent, hedge included

    def test_unlocked_passes_as_before(self):
        r = precheck.precheck(req_27oct(), now=T27, health=UNLOCKED)
        self.assertEqual((r["decision"], r["allowed_btc"]), ("REDUCE", 0.931))
        self.assertEqual(r["reasons"], ["OVER_BUDGET"])
        self.assertEqual(r["layers"]["market_health_lock"], "checked")
        self.assertFalse(r["market_health"]["locked"])
        self.assertNotIn("allowed_if_unlocked", r)
        q = dict(req_27oct(), order=dict(req_27oct()["order"], qty=0.5))
        r = precheck.precheck(q, now=T27, health=UNLOCKED)
        self.assertEqual((r["decision"], r["reasons"]), ("APPROVE", []))

    def test_health_unavailable_does_not_block(self):
        for h in (None, Counter(exc=RuntimeError("candles: connection refused")), {"error": "lookup failed"}, {"health": 50}):
            r = precheck.precheck(req_27oct(), now=T27, health=h)
            self.assertEqual((r["decision"], r["allowed_btc"]), ("REDUCE", 0.931))
            self.assertEqual(r["layers"]["market_health_lock"], "unavailable")
            self.assertEqual(r["market_health"]["status"], "unavailable")
            self.assertTrue(r["market_health"]["error"])
            self.assertNotIn("MARKET_HEALTH_LOCK", r["reasons"])
        r = precheck.precheck(req_27oct(), now=T27, health=Counter(exc=RuntimeError("candles: connection refused")))
        self.assertIn("connection refused", r["market_health"]["error"])

    def test_lock_does_not_block_an_order_that_lowers_stress(self):
        o = req_27oct()["order"]
        q = dict(req_27oct(), order=dict(o, legs=[dict(L, side="buy") for L in o["legs"]]))
        free = precheck.precheck(q, now=T27, health=UNLOCKED)
        self.assertLess(free["stress_if_full_usd"], free["stress_before_usd"])
        r = precheck.precheck(q, now=T27, health=LOCKED)
        self.assertEqual((r["decision"], r["allowed_btc"]), (free["decision"], free["allowed_btc"]))
        self.assertNotIn("MARKET_HEALTH_LOCK", r["reasons"])
        self.assertIn("lowers the book's stress", r["reason"])

    def test_hedge_surfaced_for_27oct(self):
        r = precheck.precheck(req_27oct(), now=T27, health=UNLOCKED)
        s = supervisor.evaluate(req_27oct(), now=T27)["order"]["hedge_wings"]
        w = r["hedge"]["wings"]
        self.assertEqual(r["decision"], "REDUCE")                       # the decision itself is unchanged
        self.assertGreater(w["size_btc"], r["allowed_btc"])             # a hedge keeps more size than shrinking
        self.assertLessEqual(w["stress_after_usd"], r["budget_usd"])
        self.assertEqual((w["size_btc"], w["stress_after_usd"], w["premium_usd"]), (s["size"], s["stress_after"], s["premium_paid"]))
        self.assertEqual(sorted(x["kind"] for x in w["legs"]), ["C", "P"])
        self.assertTrue(all(x["side"] == "buy" and x["model_price_usd"] > 0 for x in w["legs"]))
        self.assertIn("Black-Scholes", w["prices"])
        q = dict(req_27oct(), order=dict(req_27oct()["order"], qty=0.5))
        self.assertNotIn("hedge", precheck.precheck(q, now=T27, health=UNLOCKED))   # fits: no hedge offered

    def test_replay_keeps_its_answer_and_skips_the_health_lookup(self):
        q = dict(req_27oct(), signal_id="bot-h-1")
        first = precheck.precheck(q, now=T27, health=UNLOCKED)
        later = Counter(LOCKED)                                         # the lock comes on after the first answer
        again = precheck.precheck(dict(q), now=T27, health=later)
        self.assertTrue(again["replayed"]); self.assertEqual(later.n, 0)
        self.assertEqual((again["decision"], again["allowed_btc"], again["market_health"]),
                         (first["decision"], first["allowed_btc"], first["market_health"]))
        with self.assertRaises(precheck.Conflict):                    # another body is still refused
            precheck.precheck(dict(q, budget=9000), now=T27, health=later)
        # a BLOCK by the lock is not stored, so the same id is decided afresh once the lock lifts
        q2 = dict(req_27oct(), signal_id="bot-h-2")
        self.assertEqual(precheck.precheck(q2, now=T27, health=LOCKED)["decision"], "BLOCK")
        r = precheck.precheck(dict(q2), now=T27, health=UNLOCKED)
        self.assertEqual((r["decision"], r["replayed"]), ("REDUCE", False))

    def test_stale_signal_skips_health_lookup(self):
        import time as _t
        h = Counter(LOCKED)
        r = precheck.precheck(dict(req_27oct(), signal_ts=_t.time() - 120), now=T27, health=h)
        self.assertEqual((r["decision"], r["reasons"], h.n), ("BLOCK", ["STALE_SIGNAL"], 0))

    def test_stale_quotes_and_lock(self):
        q = dict(req_27oct(), quotes_max_age_s=1800)
        r = precheck.precheck(q, now=T27 + 3600, health=UNLOCKED)
        self.assertEqual((r["decision"], r["reasons"]), ("HOLD", ["STALE_QUOTES", "OVER_BUDGET"]))
        r = precheck.precheck(q, now=T27 + 3600, health=LOCKED)
        self.assertEqual((r["decision"], r["decision_if_unlocked"], r["reasons"][0]), ("BLOCK", "HOLD", "MARKET_HEALTH_LOCK"))


class HourlyHealthCache(unittest.TestCase):
    def setUp(self):
        self.saved = server.PC_HEALTH_SOURCE
        server.PC_HEALTH["entry"] = None

    def tearDown(self):
        server.PC_HEALTH_SOURCE = self.saved
        server.PC_HEALTH["entry"] = None

    def test_computed_once_per_hourly_bar(self):
        h = Counter(dict(UNLOCKED, bar=1797364800))
        server.PC_HEALTH_SOURCE = h
        hour = 1797364800
        for dt in (5, 60, 1800, 3599):
            self.assertFalse(server.precheck_health(now=hour + dt)["locked"])
        self.assertEqual(h.n, 1)
        server.precheck_health(now=hour + 3600 + 5)                    # a new bar: computed again, once
        server.precheck_health(now=hour + 3600 + 900)
        self.assertEqual(h.n, 3)                                       # that bar's candle was late: one look after 5 min

    def test_one_computation_under_concurrent_calls(self):
        import time as _t
        from concurrent.futures import ThreadPoolExecutor

        def slow(hour):
            slow.n += 1; _t.sleep(0.2)
            return dict(UNLOCKED, bar=hour)
        slow.n = 0
        server.PC_HEALTH_SOURCE = slow
        with ThreadPoolExecutor(8) as ex:
            out = list(ex.map(lambda _: server.precheck_health(now=1797364800 + 10), range(16)))
        self.assertEqual(slow.n, 1)
        self.assertTrue(all(o is out[0] for o in out))

    def test_failure_is_cached_and_retried_later(self):
        h = Counter(exc=OSError("network down"))
        server.PC_HEALTH_SOURCE = h
        hour = 1797364800
        self.assertIn("network down", server.precheck_health(now=hour + 10)["error"])
        server.precheck_health(now=hour + 30)
        self.assertEqual(h.n, 1)                                       # not retried on every request
        server.precheck_health(now=hour + 10 + server.PC_HEALTH_RETRY_S + 1)
        self.assertEqual(h.n, 2)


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
        cls.saved = server.PC_HEALTH_SOURCE
        cls.health = server.PC_HEALTH_SOURCE = Counter(UNLOCKED)       # no network in tests
        server.PC_HEALTH["entry"] = None
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/api/v1/precheck"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown(); cls.httpd.server_close()
        server.PC_HEALTH_SOURCE = cls.saved
        server.PC_HEALTH["entry"] = None

    def test_http_health_layer_cached(self):
        server.PC_HEALTH_SOURCE = h = Counter(LOCKED); server.PC_HEALTH["entry"] = None
        try:
            for _ in range(4):
                code, r = self.post(req_27oct())
                self.assertEqual((code, r["decision"], r["allowed_if_unlocked"]), (200, "BLOCK", 0.931))
                self.assertEqual(r["reasons"][0], "MARKET_HEALTH_LOCK")
            self.assertEqual(h.n, 1)                                   # once per hourly bar, never per request
            with urlopen(self.url, timeout=20) as g:
                d = json.loads(g.read())
            self.assertTrue(d["market_health_cached"]["locked"])
            self.assertIn("market_health_lock", d["layers"])
        finally:
            server.PC_HEALTH_SOURCE = self.health; server.PC_HEALTH["entry"] = None

    def test_http_health_failure_does_not_block(self):
        server.PC_HEALTH_SOURCE = Counter(exc=OSError("candles unreachable")); server.PC_HEALTH["entry"] = None
        try:
            code, r = self.post(req_27oct())
            self.assertEqual((code, r["decision"], r["allowed_btc"]), (200, "REDUCE", 0.931))
            self.assertEqual(r["layers"]["market_health_lock"], "unavailable")
            self.assertIn("candles unreachable", r["market_health"]["error"])
        finally:
            server.PC_HEALTH_SOURCE = self.health; server.PC_HEALTH["entry"] = None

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
        self.assertEqual((code, r["decision"], r["allowed_btc"], r["reasons"]), (409, "BLOCK", 0.0, ["SIGNAL_ID_CONFLICT"]))

    def test_api_key_when_set(self):
        server.PRECHECK_KEY = "k-test-123"
        try:
            code, r = self.post(req_27oct())
            self.assertEqual((code, r["decision"], r["allowed_btc"], r["reasons"]), (401, "BLOCK", 0.0, ["UNAUTHORIZED"]))
            rq = Request(self.url, data=json.dumps(req_27oct()).encode(),
                         headers={"Content-Type": "application/json", "X-Sentinel-Key": "k-test-123"}, method="POST")
            with urlopen(rq, timeout=20) as r2:
                self.assertEqual(r2.status, 200)
        finally:
            server.PRECHECK_KEY = None

    def test_malformed_is_block(self):
        code, r = self.post({"positions": "nonsense", "order": {"qty": "x"}})
        self.assertEqual(code, 400)
        self.assertEqual((r["decision"], r["allowed_btc"]), ("BLOCK", 0.0))
        code, r = self.post({"positions": []})
        self.assertEqual((code, r["decision"]), (400, "BLOCK"))


if __name__ == "__main__":
    unittest.main()
