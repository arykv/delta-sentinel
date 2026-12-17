"""Strategy-aware alerts: what happens after SELL 6, and the next alert.

These are unit tests of gate.decide() on a paper account (no exchange). Positions are integer lots of the BTCUSD
perpetual; the paper fill of every allowed part is assumed immediate, as in the dashboard demo.
Run: .venv/bin/python -m unittest discover -s tests -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gate  # noqa: E402


def tv(id_, side, qty, prev, nxt, strategy="straddle-bot", seq=None):
    """A TradingView-style strategy alert. prev/nxt are (direction, size) as TradingView reports them."""
    a = {"id": id_, "side": side, "qty": qty, "symbol": "BTCUSD", "strategy": strategy,
         "prev_market_position": prev[0], "prev_market_position_size": prev[1],
         "market_position": nxt[0], "market_position_size": nxt[1]}
    if seq is not None:
        a["seq"] = seq
    return a


class Base(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "t.sqlite"
        self.con = gate.connect(self.path)
        gate.reset(self.con, position=3, budget=600, loss_per_lot=100)
        gate.set_locked(self.con, True)

    def account(self):
        return self.con.execute("SELECT position FROM state WHERE account='demo'").fetchone()[0]

    def rows(self):
        return self.con.execute("SELECT COUNT(*) FROM events").fetchone()[0]


class AfterSellSix(Base):
    """The six events in the finals build order, in sequence."""

    def test_full_sequence(self):
        # 1. First alert: strategy long 3 -> short 3 (SELL 6) while new risk is locked.
        r1 = gate.decide(self.con, tv("tv-1", "sell", 6, ("long", 3), ("short", 3), seq=1))
        self.assertEqual(r1["allowed_reduce_only"], -3)
        self.assertEqual(r1["blocked"], -3)
        self.assertEqual(r1["position_after"], 0)
        self.assertEqual(self.account(), 0)
        # 2. Strategy now believes short 3, account is flat: out of sync, both shown.
        self.assertEqual(r1["strategy_position_after"], -3)
        self.assertFalse(r1["in_sync_after"])
        st = gate.strategies(self.con)[0]
        self.assertEqual((st["believed"], st["account"], st["needs_review"]), (-3, 0, True))
        # 3. Retry with the same id and payload: original receipt, no new order, no position change.
        n = self.rows()
        r2 = gate.decide(self.con, tv("tv-1", "sell", 6, ("long", 3), ("short", 3), seq=1))
        self.assertTrue(r2["duplicate"])
        self.assertEqual(self.rows(), n)
        self.assertEqual(self.account(), 0)
        # 4. Trader clears the market lock: the sync issue stays.
        gate.set_locked(self.con, False)
        self.assertTrue(gate.strategies(self.con)[0]["needs_review"])
        # 5. New event id: BUY 3 meant to close the short the account never held.
        r3 = gate.decide(self.con, tv("tv-2", "buy", 3, ("short", 3), ("flat", 0), seq=2))
        self.assertEqual(r3["allowed_reduce_only"], 0)
        self.assertEqual(r3["allowed_opening"], 0)
        self.assertEqual(r3["order_sent"], "nothing sent")
        self.assertIn("already flat", r3["reason"])
        self.assertEqual(self.account(), 0)              # no accidental long
        # 6. Strategy and account now agree (flat) but the earlier mismatch still needs the trader's review.
        st = gate.strategies(self.con)[0]
        self.assertEqual((st["believed"], st["account"], st["needs_review"]), (0, 0, True))
        r4 = gate.decide(self.con, tv("tv-3", "buy", 2, ("flat", 0), ("long", 2), seq=3))
        self.assertEqual(r4["blocked"], 2)
        self.assertIn("review", r4["reason"])
        self.assertEqual(self.account(), 0)
        # Manual recovery: the trader confirms the account position; fresh risk is then judged normally.
        gate.resync(self.con, "straddle-bot")
        r5 = gate.decide(self.con, tv("tv-4", "buy", 2, ("flat", 0), ("long", 2), seq=4))
        self.assertEqual(r5["allowed_opening"], 2)
        self.assertEqual(self.account(), 2)

    def test_plain_buy_after_mismatch_is_held(self):
        """Side and quantity alone cannot say whether BUY 3 closes a short or opens a long."""
        gate.decide(self.con, tv("tv-1", "sell", 6, ("long", 3), ("short", 3)))
        gate.set_locked(self.con, False)
        r = gate.decide(self.con, {"id": "plain-1", "side": "buy", "qty": 3, "symbol": "BTCUSD"})
        self.assertEqual(r["allowed_opening"], 0)
        self.assertEqual(r["blocked"], 3)
        self.assertIn("intent unavailable", r["reason"])
        self.assertEqual(self.account(), 0)

    def test_without_sentinel_awareness_the_plain_buy_opens_a_long(self):
        """Control: the old behaviour (no strategy fields at all) opens a long once the lock clears."""
        gate.decide(self.con, {"id": "p-1", "side": "sell", "qty": 6, "symbol": "BTCUSD"})
        gate.set_locked(self.con, False)
        r = gate.decide(self.con, {"id": "p-2", "side": "buy", "qty": 3, "symbol": "BTCUSD"})
        self.assertEqual(r["allowed_opening"], 3)
        self.assertEqual(self.account(), 3)


class EdgeCases(Base):
    def test_restart_keeps_state(self):
        gate.decide(self.con, tv("tv-1", "sell", 6, ("long", 3), ("short", 3), seq=1))
        self.con.close()
        con2 = gate.connect(self.path)
        st = gate.strategies(con2)[0]
        self.assertEqual((st["believed"], st["needs_review"]), (-3, True))
        r = gate.decide(con2, tv("tv-1", "sell", 6, ("long", 3), ("short", 3), seq=1))
        self.assertTrue(r["duplicate"])

    def test_older_event_after_newer(self):
        gate.set_locked(self.con, False)
        gate.decide(self.con, tv("tv-5", "sell", 1, ("long", 3), ("long", 2), seq=5))
        r = gate.decide(self.con, tv("tv-4", "sell", 1, ("long", 3), ("long", 2), seq=4))
        self.assertEqual(r["decision"], "rejected")
        self.assertIn("sequence", r["reason"])
        self.assertEqual(self.account(), 2)

    def test_conflicting_payload(self):
        gate.decide(self.con, tv("tv-1", "sell", 6, ("long", 3), ("short", 3)))
        r = gate.decide(self.con, tv("tv-1", "sell", 9, ("long", 3), ("short", 6)))
        self.assertEqual(r["decision"], "rejected")
        self.assertIn("different payload", r["reason"])

    def test_declared_transition_must_match_quantity(self):
        r = gate.decide(self.con, tv("tv-1", "sell", 5, ("long", 3), ("short", 3)))
        self.assertEqual(r["decision"], "rejected")
        self.assertEqual(self.rows(), 0)

    def test_flat_must_have_size_zero(self):
        r = gate.decide(self.con, tv("tv-1", "buy", 3, ("flat", 3), ("long", 6)))
        self.assertEqual(r["decision"], "rejected")

    def test_duplicate_after_fill(self):
        gate.set_locked(self.con, False)
        r1 = gate.decide(self.con, tv("tv-1", "sell", 2, ("long", 3), ("long", 1)))
        self.assertEqual(self.account(), 1)
        r2 = gate.decide(self.con, tv("tv-1", "sell", 2, ("long", 3), ("long", 1)))
        self.assertTrue(r2["duplicate"])
        self.assertEqual(r2["position_after"], r1["position_after"])
        self.assertEqual(self.account(), 1)

    def test_partial_close_in_sync(self):
        r = gate.decide(self.con, tv("tv-1", "sell", 2, ("long", 3), ("long", 1)))   # locked: exits still pass
        self.assertEqual(r["allowed_reduce_only"], -2)
        self.assertTrue(r["in_sync_after"])
        self.assertFalse(gate.strategies(self.con)[0]["needs_review"])

    def test_strategy_disagrees_with_account_from_the_start(self):
        """Strategy thinks it is flat but the account is long 3: opening risk held, nothing assumed."""
        gate.set_locked(self.con, False)
        r = gate.decide(self.con, tv("tv-1", "buy", 2, ("flat", 0), ("long", 2)))
        self.assertEqual(r["allowed_opening"], 0)
        self.assertEqual(self.account(), 3)
        self.assertTrue(gate.strategies(self.con)[0]["needs_review"])

    def test_missed_alert_gap(self):
        """The strategy's previous position does not match what Sentinel last saw from it."""
        gate.set_locked(self.con, False)
        gate.decide(self.con, tv("tv-1", "sell", 1, ("long", 3), ("long", 2)))
        r = gate.decide(self.con, tv("tv-3", "buy", 2, ("long", 4), ("long", 6)))
        self.assertEqual(r["allowed_opening"], 0)
        self.assertTrue(gate.strategies(self.con)[0]["needs_review"])

    def test_second_strategy_cannot_claim_the_net_position(self):
        gate.set_locked(self.con, False)
        gate.decide(self.con, tv("tv-1", "sell", 1, ("long", 3), ("long", 2)))
        r = gate.decide(self.con, tv("tv-2", "sell", 2, ("long", 2), ("flat", 0), strategy="other-bot"))
        self.assertEqual(r["decision"], "hold")
        self.assertIn("ownership", r["reason"])
        self.assertEqual(self.account(), 2)

    def test_lock_does_not_clear_review_and_review_does_not_clear_lock(self):
        gate.decide(self.con, tv("tv-1", "sell", 6, ("long", 3), ("short", 3)))
        gate.resync(self.con, "straddle-bot")
        r = gate.decide(self.con, tv("tv-2", "sell", 1, ("flat", 0), ("short", 1)))
        self.assertEqual(r["blocked"], -1)
        self.assertIn("locked", r["reason"])


if __name__ == "__main__":
    unittest.main()
