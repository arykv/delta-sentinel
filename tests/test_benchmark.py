"""Break-it benchmark: synthetic bot signals with faults through the real precheck. Every fault type must appear and be
caught, duplicates must get the identical answer, and the run must leave the shared id store as it found it."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="sentinel-bench-")
os.environ.setdefault("SENTINEL_STATE_DIR", TMP)
os.environ.setdefault("SENTINEL_DB", os.path.join(TMP, "ledger.sqlite"))
os.environ["SENTINEL_TESTNET_ENV_FILE"] = os.path.join(TMP, "no-such-testnet.env")
os.environ["SENTINEL_GOOGLE_ENV_FILE"] = os.path.join(TMP, "no-such-google.env")
os.environ.pop("DELTA_TESTNET_API_KEY", None); os.environ.pop("DELTA_TESTNET_API_SECRET", None)

import benchmark  # noqa: E402
import precheck  # noqa: E402


class Benchmark(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = set(getattr(precheck, "_SEEN", {}))
        t = time.perf_counter()
        cls.r = benchmark.run(60, 7)
        cls.secs = time.perf_counter() - t

    def test_every_fault_type_appears_and_is_caught(self):
        got = {f["type"]: f for f in self.r["faults"]}
        self.assertEqual(set(got), set(benchmark.FAULTS))
        for f in got.values():
            self.assertGreaterEqual(f["total"], 1, f["type"])
            self.assertEqual(f["caught"], f["total"], f["type"])
        self.assertEqual(self.r["mix"]["signals"], 60)

    def test_duplicates_get_the_identical_answer(self):
        accts = benchmark.accounts()
        specs = benchmark.generate(60, 7, accts)
        dups = [i for i, s in enumerate(specs) if s["kind"] == "duplicate_retry"]
        self.assertTrue(dups)
        d = next(f for f in self.r["faults"] if f["type"] == "duplicate_retry")
        self.assertEqual(d["check"]["replayed"], d["total"])          # answered from the store, not decided twice
        ex = next(x for x in self.r["examples"] if x["type"] == "duplicate_retry")
        self.assertTrue(ex["replayed"]); self.assertEqual(ex["http"], 200)

    def test_stale_malformed_conflict_refused(self):
        ex = {x["type"]: x for x in self.r["examples"]}
        self.assertEqual((ex["stale_signal"]["decision"], ex["stale_signal"]["allowed_btc"]), ("BLOCK", 0.0))
        self.assertEqual((ex["malformed"]["http"], ex["malformed"]["decision"], ex["malformed"]["allowed_btc"]),
                         (400, "BLOCK", 0.0))
        self.assertEqual((ex["conflicting_retry"]["http"], ex["conflicting_retry"]["allowed_btc"]), (409, 0.0))

    def test_budget_held_and_no_false_blocks(self):
        self.assertEqual(self.r["clean"]["false_blocks"], 0)
        self.assertEqual(self.r["clean"]["missed_breaches"], 0)
        self.assertEqual(self.r["with_sentinel"]["over_budget"], 0)
        self.assertGreater(self.r["without_sentinel"]["over_budget"], 0)
        b = next(f for f in self.r["faults"] if f["type"] == "burst_over_budget")
        self.assertEqual(b["check"]["each_order_fit_alone"], b["total"])
        self.assertEqual(b["check"]["over_budget_without_sentinel"], b["total"])

    def test_deterministic_and_fast(self):
        self.assertLess(self.secs, 10)
        again = benchmark.run(60, 7)
        self.assertEqual(again["signals_digest"], self.r["signals_digest"])
        self.assertEqual(again["decisions_digest"], self.r["decisions_digest"])
        self.assertNotEqual(benchmark.run(60, 8)["signals_digest"], self.r["signals_digest"])

    def test_id_store_left_clean(self):
        self.assertEqual({k for k in getattr(precheck, "_SEEN", {}) if str(k).startswith("bench-")}, set())
        self.assertTrue(self.before <= set(getattr(precheck, "_SEEN", {})))

    def test_n_capped(self):
        self.assertEqual((benchmark.clamp_n(10 ** 6), benchmark.clamp_n(1)), (2000, 40))
        self.assertEqual(len(benchmark.generate(2000, 1, benchmark.accounts())), 2000)
        with self.assertRaises(ValueError):
            benchmark.run("lots", 7)


class BenchmarkHTTP(unittest.TestCase):
    def test_endpoint(self):
        import server
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{httpd.server_address[1]}/api/v1/benchmark?n=50&seed=3"
            with urlopen(url, timeout=60) as r:
                d = json.loads(r.read())
            self.assertTrue(d["ok"]); self.assertEqual((d["n"], d["seed"]), (50, 3))
            self.assertIn("synthetic", d["synthetic"])
        finally:
            httpd.shutdown(); httpd.server_close()


if __name__ == "__main__":
    unittest.main()
