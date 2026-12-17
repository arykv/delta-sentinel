"""marketplace.py on a fixed sample: never touches the network (marketplace._get is replaced in every test)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import marketplace  # noqa: E402

# Six real rows from Delta India GET /v2/strategies (17 Dec 2026), trimmed to the fields marketplace.py reads.
SAMPLE = [
    {"id": 4, "name": "XRP Directional", "tags": ["Futures", "Directional", "Hybrid Swing", "1x Leverage", "Reinvested"], "stats": {"subscribers": 912, "pnl": "41809.83", "aum": "299182.03"}, "specs": {"settling_asset_id": 14}, "positions": []},
    {"id": 11, "name": "ETH Momentum", "tags": ["Futures", "Directional", "Hybrid Swing", "1x Leverage", "Reinvested"], "stats": {"subscribers": 97, "pnl": "-1365.84", "aum": "18155.23"}, "specs": {"settling_asset_id": 14}, "positions": [{"product_symbol": "ETHUSD", "size": -1121}]},
    {"id": 16, "name": "BTC Consistent Strangles", "tags": ["Options", "Strangle", "15x leverage", "Low Volatility", "Harvest"], "stats": {"subscribers": 375, "pnl": "15688.11", "aum": "222854.97"}, "specs": {"settling_asset_id": 14}, "positions": []},
    {"id": 17, "name": "BTC Profit Engine", "tags": ["Options", "Premium Selling", "25x leverage", "Low/Medium Volatility", "Harvest"], "stats": {"subscribers": 55, "pnl": "-784.22", "aum": "8808.11"}, "specs": {"settling_asset_id": 14}, "positions": []},
    {"id": 18, "name": "ETH Consistent Strangles", "tags": ["Options", "Strangle", "10x leverage", "Medium Volatility", "Harvest"], "stats": {"subscribers": 340, "pnl": "-29519.89", "aum": "101462.91"}, "specs": {"settling_asset_id": 14}, "positions": []},
    {"id": 21, "name": "ETH Momentum - 2X Leverage", "tags": ["Futures", "Directional", "2x leverage", "Reinvested", "Hybrid Swing"], "stats": {"subscribers": 166, "pnl": "6816.97", "aum": "46335.60"}, "specs": {"settling_asset_id": 14}, "positions": [{"product_symbol": "ETHUSD", "size": -4133}]},
]


def _no_network(*a, **k):
    raise AssertionError("test tried to reach the network")


class Marketplace(unittest.TestCase):
    def setUp(self):
        self._get = marketplace._get
        marketplace._get = _no_network
        marketplace._CACHE.update(val=None, until=0.0)

    def tearDown(self):
        marketplace._get = self._get
        marketplace._CACHE.update(val=None, until=0.0)

    def test_counts_and_sums_match_the_sample(self):
        s = marketplace.summarise(SAMPLE, 1797000000, "test")
        self.assertEqual(s["strategies"], 6)
        self.assertEqual(s["subscriptions"], 912 + 97 + 375 + 55 + 340 + 166)
        self.assertAlmostEqual(s["aum_usd"], 696798.85, places=2)          # exact sum of the six "aum" strings
        self.assertEqual((s["options"]["strategies"], s["futures"]["strategies"]), (3, 3))
        self.assertEqual(s["by_underlying"], {"BTC": 2, "ETH": 3, "XRP": 1})
        self.assertEqual(s["btc_options"]["strategies"], 2)
        self.assertEqual(s["btc_options"]["subscriptions"], 430)
        self.assertAlmostEqual(s["btc_options"]["aum_usd"], 231663.08, places=2)
        self.assertEqual(s["fetched_utc"], "2026-12-11T14:40:00Z")

    def test_same_contract_same_side_is_found(self):
        sh = marketplace.summarise(SAMPLE)["same_contract_same_side"]
        self.assertEqual(len(sh), 1)
        self.assertEqual((sh[0]["product_symbol"], sh[0]["side"]), ("ETHUSD", "short"))
        self.assertEqual([x["strategy"] for x in sh[0]["strategies"]], ["ETH Momentum", "ETH Momentum - 2X Leverage"])

    def test_opposite_sides_are_not_stacked(self):
        rows = json.loads(json.dumps(SAMPLE))
        rows[5]["positions"][0]["size"] = 4133                             # one long, one short: no shared side
        self.assertEqual(marketplace.summarise(rows)["same_contract_same_side"], [])

    def test_non_usd_capital_is_left_out_of_the_sum(self):
        rows = json.loads(json.dumps(SAMPLE))
        rows[0]["specs"]["settling_asset_id"] = 3                         # hypothetical non-USD row
        s = marketplace.summarise(rows)
        self.assertAlmostEqual(s["aum_usd"], 696798.85 - 299182.03, places=2)
        self.assertEqual(s["aum_not_usd_settled"], 1)

    def test_underlying_is_read_from_whole_words(self):
        self.assertEqual(marketplace.underlying("BTC Adaptive Algo - 2X Leverage"), "BTC")
        self.assertEqual(marketplace.underlying("Quant Gold Edge"), "other")
        self.assertEqual(marketplace.underlying(None), "other")

    def test_trim_drops_backtest_and_keeps_what_is_read(self):
        raw = dict(SAMPLE[1], backtest={"pnl_chart": [[1, 2, 3]]}, description="long text",
                   specs={"settling_asset_id": 14, "leg_keys": ["leg_1"], "leg_1": {"leverage": 1}, "max_copy_amount": "10000"})
        t = marketplace.trim(raw)
        self.assertNotIn("backtest", t)
        self.assertNotIn("description", t)
        self.assertEqual(t["specs"], {"settling_asset_id": 14, "leg_keys": ["leg_1"], "leg_1": {"leverage": 1}})
        self.assertEqual(marketplace.summarise([t])["subscriptions"], 97)

    def test_live_answer_is_cached_for_15_minutes(self):
        calls = []
        marketplace._get = lambda url, timeout=None: calls.append(url) or {"success": True, "result": SAMPLE}
        a = marketplace.view(now=1000.0)
        b = marketplace.view(now=1000.0 + 14 * 60)
        self.assertTrue(a["live"])
        self.assertIs(a, b)
        self.assertEqual(len(calls), 1)
        marketplace.view(now=1000.0 + 16 * 60)
        self.assertEqual(len(calls), 2)

    def test_falls_back_to_the_snapshot_with_its_own_time(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "snap.json"
            f.write_text(json.dumps({"source": "https://cdn.india.deltaex.org/v2/strategies", "fetched_unix": 1797000000,
                                     "result": SAMPLE}))
            v = marketplace.view(now=5000.0, snapshot_path=f)
        self.assertTrue(v["ok"])
        self.assertFalse(v["live"])
        self.assertEqual(v["fetched_utc"], "2026-12-11T14:40:00Z")
        self.assertEqual(v["strategies"], 6)

    def test_no_live_answer_and_no_snapshot_is_an_error_not_made_up_numbers(self):
        v = marketplace.view(now=9000.0, snapshot_path=Path(tempfile.gettempdir()) / "no-such-marketplace-snapshot.json")
        self.assertFalse(v["ok"])
        self.assertNotIn("strategies", v)

    def test_saved_snapshot_in_repo_is_readable(self):
        snap = marketplace.load_snapshot()
        if snap is None:
            self.skipTest("data/marketplace_snapshot.json not saved")
        s = marketplace.summarise(snap["result"], snap.get("fetched_unix"), snap.get("source"))
        self.assertGreater(s["strategies"], 0)
        self.assertTrue(s["fetched_utc"])


if __name__ == "__main__":
    unittest.main()
