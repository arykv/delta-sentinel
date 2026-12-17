"""xray.py on fixed inline samples: never touches the network (marketplace._get is replaced in every test)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import marketplace  # noqa: E402
import supervisor  # noqa: E402
import xray  # noqa: E402

NOW = 1797506585.0                                   # 2026-12-17T11:23:05Z
STRATS = [
    {"id": 11, "name": "ETH Momentum", "tags": ["Futures"], "stats": {"subscribers": 97, "aum": "18155.23"},
     "specs": {"max_copy_amount": "10000"}, "positions": [{"product_symbol": "ETHUSD", "size": -1121}]},
    {"id": 16, "name": "BTC Consistent Strangles", "tags": ["Options"], "stats": {"subscribers": 376, "aum": "222954.97"},
     "specs": {}, "positions": []},
    {"id": 90, "name": "Made-up BTC Short Call", "tags": ["Options"], "stats": {"subscribers": 10, "aum": "10000"},
     "specs": {}, "positions": [{"product_symbol": "C-BTC-99000-251226", "size": -100}]},
    {"id": 91, "name": "Unknown leg", "tags": ["Futures"], "stats": {"subscribers": 1, "aum": "100"},
     "specs": {}, "positions": [{"product_symbol": "NOPEUSD", "size": 3}]},
]
TICKERS = {
    "ETHUSD": {"mark_price": "1440", "contract_value": "0.01", "contract_type": "perpetual_futures"},
    "C-BTC-99000-251226": {"spot_price": "90000", "strike_price": "99000", "contract_value": "0.001",
                           "contract_type": "call_options", "mark_vol": "0.5", "quotes": {"mark_iv": "0.5"}},
}
DAY = 86400
ANALYTICS = {"30d": [{"strategy_id": 11, "roi": "-13.12", "max_drawdown": "20", "initial_capital": "1000",
                      "roi_chart": [{"time": 0, "roi": "-2"}, {"time": 2 * DAY, "roi": "-3"}, {"time": 6 * DAY, "roi": "-4"},
                                    {"time": 7 * DAY, "roi": "10"}, {"time": 20 * DAY, "roi": "-1"}]}],
             "90d": [{"strategy_id": 11, "roi": "-8.95", "roi_chart": [{"time": 0, "roi": "-10.56"}, {"time": 7 * DAY, "roi": "1.6"}]}]}


def _no_network(*a, **k):
    raise AssertionError("test tried to reach the network")


class Xray(unittest.TestCase):
    def setUp(self):
        self._get = marketplace._get
        marketplace._get = _no_network
        xray._CACHE.update(val=None, until=0.0)

    def tearDown(self):
        marketplace._get = self._get
        xray._CACHE.update(val=None, until=0.0)

    def test_linear_short_loses_on_the_up_move(self):
        v = xray.compute(STRATS, TICKERS, ANALYTICS, NOW, "test")
        r = next(x for x in v["rows"] if x["id"] == 11)
        self.assertAlmostEqual(r["stress_loss_usd"], 1121 * 0.01 * 1440 * 0.05, places=2)   # 807.12
        self.assertAlmostEqual(r["stress_loss_pct_aum"], 807.12 / 18155.23 * 100, places=6)
        self.assertAlmostEqual(r["loss_at_max_copy_usd"], 807.12 / 18155.23 * 10000, places=6)
        self.assertAlmostEqual(r["loss_per_avg_subscriber_usd"], 807.12 / 97, places=6)
        self.assertIn("+5%", r["worst_scenario"])

    def test_option_leg_uses_supervisor_bs_with_iv_shock(self):
        v = xray.compute(STRATS, TICKERS, {}, NOW, "test")
        r = next(x for x in v["rows"] if x["id"] == 90)
        T = (xray._expiry_unix("C-BTC-99000-251226") - NOW) / supervisor.YEAR_S
        v0 = supervisor.bs(90000, 99000, T, 0.5, "C")
        up = supervisor.bs(94500, 99000, T, 0.6, "C")
        self.assertAlmostEqual(r["stress_loss_usd"], round(100 * 0.001 * (up - v0), 2), places=2)
        self.assertEqual(xray._expiry_unix("C-BTC-99000-251226"), 1798200000.0)      # 2026-12-25T12:00:00Z

    def test_ranking_no_positions_and_unpriced_legs(self):
        v = xray.compute(STRATS, TICKERS, {}, NOW, "test")
        self.assertEqual(v["strategies"], 4)
        self.assertEqual(v["with_positions"], 3)
        self.assertEqual(v["priced"], 2)
        pct = [r["stress_loss_pct_aum"] for r in v["rows"] if r.get("stress_loss_pct_aum") is not None]
        self.assertEqual(pct, sorted(pct, reverse=True))
        idle = next(x for x in v["rows"] if x["id"] == 16)
        self.assertEqual(idle["positions"], 0)
        self.assertNotIn("stress_loss_usd", idle)
        bad = next(x for x in v["rows"] if x["id"] == 91)
        self.assertEqual(bad["not_priced"], ["NOPEUSD: no ticker"])
        self.assertNotIn("stress_loss_usd", bad)

    def test_history_windows(self):
        h = xray.history(ANALYTICS)[11]
        self.assertEqual(h["30d"]["worst_7d_window_pct"], -9.0)     # days 0..6: -2 -3 -4
        self.assertEqual(h["30d"]["worst_day_pct"], -4.0)
        self.assertEqual(h["90d"]["worst_week_pct"], -10.56)
        self.assertEqual(h["30d"]["roi_pct"], -13.12)
        v = xray.compute(STRATS, TICKERS, {}, NOW)
        self.assertEqual(next(x for x in v["rows"] if x["id"] == 11)["history"], {})     # no history: nothing invented

    def test_view_falls_back_to_snapshot_then_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "snap.json"
            p.write_text(json.dumps({"source": "s", "fetched_unix": NOW, "strategies": STRATS, "tickers": TICKERS, "analytics": ANALYTICS}))
            v = xray.view(now=1.0, snapshot_path=p)
            self.assertTrue(v["ok"])
            self.assertFalse(v["live"])
            self.assertEqual(v["fetched_utc"], "2026-12-17T11:23:05Z")
            xray._CACHE.update(val=None, until=0.0)
            v = xray.view(now=1.0, snapshot_path=Path(d) / "missing.json")
            self.assertFalse(v["ok"])
            self.assertNotIn("rows", v)

    def test_view_caches_for_15_minutes(self):
        calls = []

        def fake(url, timeout=None):
            calls.append(url)
            if url.endswith("/v2/strategies"):
                return {"success": True, "result": STRATS[:1]}
            if "/tickers/" in url:
                return {"success": True, "result": TICKERS["ETHUSD"]}
            return {"success": True, "result": []}
        marketplace._get = fake
        a = xray.view(now=1000.0)
        n = len(calls)
        b = xray.view(now=1000.0 + 14 * 60)
        self.assertIs(a, b)
        self.assertEqual(len(calls), n)
        self.assertTrue(a["live"])
        self.assertAlmostEqual(a["rows"][0]["stress_loss_usd"], 807.12, places=2)


if __name__ == "__main__":
    unittest.main()
