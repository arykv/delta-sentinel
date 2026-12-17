"""Post-entry monitor (alerts only). No network."""
import unittest

import monitor

H, D = 3600, 86400
T = 1_800_000_000


def book(qty, last, cash_extra=0.0, peak=20_000.0, settle=T + 3 * D):
    legs = [{"sym": "C", "kind": "C", "K": 45000, "settle": settle, "qty": -qty, "last": last},
            {"sym": "P", "kind": "P", "K": 45000, "settle": settle, "qty": -qty, "last": last}]
    return {"Straddle 3d": {"cash": 20_000 + qty * 2 * last + cash_extra, "legs": legs, "peak": peak, "stopped": False}}


class TestMonitor(unittest.TestCase):
    def kinds(self, out):
        return {a["kind"] for a in out[1]}

    def test_empty_book_no_alerts(self):
        self.assertEqual(monitor.check({"x": {"cash": 1, "legs": [], "peak": 1}}, 45000, T), (0.0, []))

    def test_small_book_within_budget(self):
        out = monitor.check(book(0.2, 1000.0), 45000, T)
        self.assertLess(out[0], 3000); self.assertEqual(self.kinds(out), set())

    def test_big_book_over_budget(self):
        out = monitor.check(book(4.0, 1000.0), 45000, T)
        self.assertGreater(out[0], 3000); self.assertIn("over_budget", self.kinds(out))

    def test_near_stop_scaled(self):
        # 1 BTC, peak 20,000: scaled stop at 18,000. Equity 18,400 has used 80% of the distance.
        out = monitor.check(book(0.2, 1000.0, cash_extra=-1600.0), 45000, T)
        self.assertIn("near_stop", self.kinds(out))

    def test_expiry_soon_and_health(self):
        out = monitor.check(book(0.2, 1000.0, settle=T + 2 * H), 45000, T, health={"health": 30, "locked": True})
        self.assertTrue({"expiry_soon", "health_locked"} <= self.kinds(out))

    def test_no_stop_rule_no_stop_alert(self):
        out = monitor.check(book(0.2, 1000.0, cash_extra=-1600.0), 45000, T, stop_rule=None)
        self.assertNotIn("near_stop", self.kinds(out))


if __name__ == "__main__":
    unittest.main()
