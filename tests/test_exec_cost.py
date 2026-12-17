"""Execution Cost Detector (exec_cost.py) on small synthetic order-book snapshots.

Run: .venv/bin/python -m unittest discover -s tests -v
"""
import calendar
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import exec_cost as ec  # noqa: E402

COLS = ["symbol", "strike", "mark", "spot", "oi", "best_bid", "best_ask", "bid_iv", "ask_iv", "mark_iv",
        "bid_size", "ask_size", "ts_us"]
T0 = calendar.timegm((2026, 12, 15, 12, 0, 0))      # 15 Dec 2026 12:00 UTC
SPOT = 50000.0


def row(sym, mark=1000, bid=990, ask=1010, bid_size=1500, ask_size=1500, spot=SPOT):
    """One recorder row; numbers as strings, as Delta's API returns them."""
    strike = sym.split("-")[2]
    s = lambda x: None if x is None else str(x)
    return [sym, strike, s(mark), s(spot), "1.0", s(bid), s(ask), "0.6", "0.62", "0.61", s(bid_size), s(ask_size),
            T0 * 10**6]


def snapshot(rows, t=T0):
    return {"t": t, "cols": COLS, "rows": rows}


def chain(expiry, strikes, kinds="CP", **kw):
    return [row(f"{k}-BTC-{K}-{expiry}", **kw) for K in strikes for k in kinds]


STRIKES = [47000, 47500, 49000, 50000, 50500, 52000, 52500, 53000]


def fixture(**kw):
    """Expiries 16 Dec (24 h), 17 Dec (48 h), 18 Dec (72 h), 20 Dec (120 h), 22 Dec (168 h, calls only), 23 Dec (192 h)."""
    rows = []
    for exp in ("161226", "171226", "181226", "201226", "231226"):
        rows += chain(exp, STRIKES, **kw)
    rows += chain("221226", STRIKES, kinds="C", **kw)
    return snapshot(rows)


class Choose(unittest.TestCase):
    def test_straddle_nearest_tenor_atm(self):
        o = ec.choose(fixture(), ec.BOTS[0])
        self.assertEqual(o["settle"], calendar.timegm((2026, 12, 18, 12, 0, 0)))
        self.assertEqual(o["C"], (50000.0, "C-BTC-50000-181226"))
        self.assertEqual(o["P"], (50000.0, "P-BTC-50000-181226"))
        self.assertEqual(o["hours_to_settle"], 72.0)

    def test_strangle_needs_call_and_put_and_picks_5pct_strikes(self):
        # 22 Dec is exactly t + 168 h but lists only calls, so 23 Dec (24 h off) beats 20 Dec (48 h off).
        o = ec.choose(fixture(), ec.BOTS[1])
        self.assertEqual(o["settle"], calendar.timegm((2026, 12, 23, 12, 0, 0)))
        self.assertEqual(o["C"], (52500.0, "C-BTC-52500-231226"))     # 50,000 x 1.05
        self.assertEqual(o["P"], (47500.0, "P-BTC-47500-231226"))     # 50,000 x 0.95

    def test_min_hours_excludes_nearer_settlement(self):
        # t = 13:00 UTC: 17 Dec is 47 h away (< 48 h minimum) although nearest to t + 72 h; 20 Dec is chosen.
        rows = chain("171226", STRIKES) + chain("201226", STRIKES)
        o = ec.choose(snapshot(rows, t=T0 + 3600), ec.BOTS[0])
        self.assertEqual(o["settle"], calendar.timegm((2026, 12, 20, 12, 0, 0)))

    def test_nothing_qualifies(self):
        self.assertIsNone(ec.choose(snapshot(chain("161226", STRIKES)), ec.BOTS[1]))

    def test_bots_match_the_backtests(self):
        try:
            from replay2 import BOTS
        except Exception as e:                                     # replay2 pulls in scipy and the study data layer
            self.skipTest(f"replay2 not importable: {e!r}")
        self.assertEqual(ec.BOTS, BOTS)

    def test_settlement_from_symbol_matches_delta_catalogue(self):
        f = Path(ec.HERE) / "data" / "live_options.json"
        if not f.exists():
            self.skipTest("no data/live_options.json")
        prods = json.loads(f.read_text())["products"]
        for p in prods:
            want = calendar.timegm(tuple(int(x) for x in p["settlement_time"][:19].replace("T", "-").replace(":", "-")
                                         .split("-")) + (0, 0, 0))
            self.assertEqual(ec.settle_time(p["symbol"]), want, p["symbol"])
            self.assertEqual(float(p["contract_value"]), ec.CONTRACT_BTC)


class Cost(unittest.TestCase):
    def test_sell_one_btc_spread_fee_gst(self):
        a = ec.assess(fixture(), ["C-BTC-50000-181226"])
        L = a["legs"][0]
        self.assertEqual(L["contracts"], 1000)
        self.assertAlmostEqual(L["premium_at_mark_usd"], 1000.0)
        self.assertAlmostEqual(L["premium_at_exec_usd"], 990.0)
        self.assertAlmostEqual(L["spread_cost_usd"], 10.0)                # (1000 - 990) x 1 BTC
        self.assertAlmostEqual(L["fee_usd"], 0.0001 * 50000 * 1.18)       # 0.01% of $50,000 notional + 18% GST
        self.assertFalse(L["fee_capped"])
        self.assertAlmostEqual(L["net_cash_usd"], 990 - 5.9, places=2)
        self.assertAlmostEqual(a["total_cost_usd"], 15.9)
        self.assertAlmostEqual(a["spread_pct"], 1.0)
        self.assertAlmostEqual(a["total_pct"], 1.59)
        self.assertAlmostEqual(a["assumed_cost_usd"], 15.0)
        self.assertAlmostEqual(a["vs_assumed_usd"], 0.9)
        self.assertTrue(a["depth_ok"])
        self.assertEqual(a["flags"], [])
        self.assertIsNone(a["edge_destroyed"])

    def test_fee_capped_at_premium_share(self):
        snap = snapshot([row("P-BTC-40000-181226", mark=100, bid=90, ask=110)])
        L = ec.assess(snap, ["P-BTC-40000-181226"])["legs"][0]
        self.assertTrue(L["fee_capped"])                                  # $5 on notional > 3.5% of $90 premium
        self.assertAlmostEqual(L["fee_usd"], 0.035 * 90 * 1.18, places=4)

    def test_buy_side_pays_ask(self):
        a = ec.assess(fixture(), [{"symbol": "P-BTC-50000-181226", "side": "buy", "qty_btc": 0.5}])
        L = a["legs"][0]
        self.assertEqual(L["contracts"], 500)
        self.assertAlmostEqual(L["spread_cost_usd"], 5.0)                 # (1010 - 1000) x 0.5 BTC
        self.assertAlmostEqual(L["fee_usd"], 0.0001 * 500 * 0.001 * 50000 * 1.18)
        self.assertLess(L["net_cash_usd"], 0)

    def test_thin_book_fraction_and_lower_bound(self):
        snap = snapshot([row("C-BTC-50000-181226", bid_size=400)])
        a = ec.assess(snap, ["C-BTC-50000-181226"])
        self.assertFalse(a["depth_ok"])
        self.assertTrue(a["cost_is_lower_bound"])
        self.assertAlmostEqual(a["min_depth_fraction"], 0.4)
        self.assertIn("THIN_BOOK", a["flags"])

    def test_missing_bid_or_symbol_fails_closed(self):
        snap = snapshot([row("C-BTC-50000-181226", bid=None), row("P-BTC-50000-181226", bid="0")])
        a = ec.assess(snap, ["C-BTC-50000-181226", "P-BTC-50000-181226"], edge_usd=1e6)
        self.assertFalse(a["priced"])
        self.assertIsNone(a["total_pct"])
        self.assertIn("NO_BID", a["flags"])
        self.assertTrue(a["edge_destroyed"])
        self.assertIn("EDGE_DESTROYED", a["flags"])
        b = ec.assess(snap, ["C-BTC-99999-181226"], edge_usd=10)
        self.assertIn("NO_QUOTE", b["flags"])
        self.assertTrue(b["edge_destroyed"])

    def test_edge_destroyed_threshold(self):
        legs = ["C-BTC-50000-181226", "P-BTC-50000-181226"]               # total cost 2 x $15.90 = $31.80
        self.assertTrue(ec.assess(fixture(), legs, edge_usd=31.8)["edge_destroyed"])   # cost >= edge
        self.assertTrue(ec.assess(fixture(), legs, edge_usd=30)["edge_destroyed"])
        ok = ec.assess(fixture(), legs, edge_usd=100)
        self.assertFalse(ok["edge_destroyed"])
        self.assertAlmostEqual(ok["edge_after_costs_usd"], 68.2)
        self.assertNotIn("EDGE_DESTROYED", ok["flags"])

    def test_bad_side_rejected(self):
        with self.assertRaises(ValueError):
            ec.assess(fixture(), [{"symbol": "C-BTC-50000-181226", "side": "short"}])


class Summary(unittest.TestCase):
    def test_quantiles(self):
        self.assertEqual(ec._quantile([1, 2, 3, 4], .5), 2.5)
        self.assertAlmostEqual(ec._quantile(list(range(11)), .9), 9.0)
        self.assertIsNone(ec._quantile([], .5))

    def test_summary_over_snapshots_and_verdicts(self):
        wide = fixture(bid=985, ask=1015)                                  # 1.5% spread + 0.59% fee = 2.09%
        tight = fixture(bid=999, ask=1001)                                 # 0.1% spread + 0.59% fee = 0.69%
        tight["t"] = T0 + 300
        s = ec.summarise([wide, tight, tight | {"t": T0 + 600}])
        self.assertEqual(s["n_snapshots"], 3)
        self.assertEqual(s["first_t"], T0)
        self.assertEqual(s["last_t"], T0 + 600)
        st = s["bots"]["Straddle 3d"]["entry_sell_all_in_pct"]
        self.assertEqual(st["n"], 3)
        self.assertAlmostEqual(st["median"], 0.69)
        self.assertAlmostEqual(st["p90"], 0.69 + 0.8 * (2.09 - 0.69), places=3)   # 1.81%
        self.assertAlmostEqual(st["share_above_assumed"], 0.333)
        self.assertTrue(s["bots"]["Straddle 3d"]["verdict"].startswith("MIXED"))
        self.assertEqual(s["bots"]["Strangle 7d"]["entry_sell_all_in_pct"]["n"], 3)
        self.assertEqual(s["bots"]["Straddle 3d"]["entry_hours_12_13_utc_all_in_pct"]["n"], 3)
        self.assertEqual(s["latest"]["t"], T0 + 600)
        self.assertEqual([e["bot"] for e in s["latest"]["entries"]], ["Straddle 3d", "Strangle 7d"])
        self.assertTrue(s["headline"].startswith("Median entry cost is within"))
        json.dumps(s)                                                      # the CLI writes it as JSON

    def test_verdict_above(self):
        wide = fixture(bid=970, ask=1030)                                  # 3% spread
        s = ec.summarise([wide])
        self.assertTrue(s["bots"]["Strangle 7d"]["verdict"].startswith("ABOVE"))
        self.assertIn("optimistic", s["headline"])

    def test_empty(self):
        s = ec.summarise([])
        self.assertEqual(s["n_snapshots"], 0)
        self.assertIsNone(s["latest"])
        self.assertEqual(s["bots"]["Straddle 3d"]["verdict"], "NO_DATA")

    def test_load_skips_partial_line(self):
        d = Path(tempfile.mkdtemp())
        (d / "2026-12-15.jsonl").write_text(json.dumps(fixture()) + "\n" + '{"t": 1, "cols": ["sym')
        got = list(ec.load_snapshots(d))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["t"], T0)


if __name__ == "__main__":
    unittest.main()
