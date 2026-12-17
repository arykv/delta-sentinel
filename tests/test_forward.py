"""Forward runner loop (operational amendment, 16 Dec): ordering, missed bars, no decision before T0. No network."""
import json
import tempfile
import unittest
from pathlib import Path

import forward as fw

H, D = fw.HOUR, fw.DAY


class TestStep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        out = Path(self.tmp.name)
        self.saved = (fw.OUT, fw.LEDGER, fw.STATE, fw.mark_hour, fw.decide, fw.snapshot_at)
        fw.OUT, fw.LEDGER, fw.STATE = out, out / "ledger.jsonl", out / "state.json"
        self.calls = []
        fw.mark_hour = lambda t, s: self.calls.append(("mark", t))
        self.real_decide = self.saved[4]
        fw.decide = lambda t, s, now=None: (self.calls.append(("decide", t)), s["decided"].append(t), True)[2]
        self.s = fw.load_state(); self.s.update(marked=[], missed=[])

    def tearDown(self):
        fw.OUT, fw.LEDGER, fw.STATE, fw.mark_hour, fw.decide, fw.snapshot_at = self.saved
        self.tmp.cleanup()

    def test_nothing_before_t0(self):
        fw.step(self.s, fw.T0 - 10 * 60)
        self.assertEqual(self.calls, [])

    def test_first_decision_at_t0(self):
        fw.step(self.s, fw.T0 + 7 * 60)
        self.assertEqual(self.calls, [("decide", fw.T0)])

    def test_marks_before_decision_on_later_days(self):
        self.s["decided"].append(fw.T0)
        d = fw.T0 + D
        fw.step(self.s, d + 7 * 60)
        self.assertEqual(self.calls, [("mark", d), ("decide", d)])

    def test_decided_once(self):
        fw.step(self.s, fw.T0 + 7 * 60); fw.step(self.s, fw.T0 + 8 * 60)
        self.assertEqual([c for c in self.calls if c[0] == "decide"], [("decide", fw.T0)])

    def test_missed_bar_logged_once(self):
        fw.decide = self.real_decide
        fw.snapshot_at = lambda t, slack=20 * 60: None
        now = fw.T0 + 7 * 60
        self.assertFalse(fw.decide(fw.T0, self.s, now))                 # recorder may still write a snapshot
        now = fw.T0 + 3 * H                                              # e.g. the Mac slept through the bar
        self.assertEqual(fw.decide(fw.T0, self.s, now), "missed")
        fw.step(self.s, now)                                             # must not log the same bar again
        rows = [json.loads(x) for x in fw.LEDGER.read_text().splitlines()]
        self.assertEqual([r["event"] for r in rows if r["event"] == "missed_decision"], ["missed_decision"])
        self.assertIn(fw.T0, self.s["missed"])


if __name__ == "__main__":
    unittest.main()
