"""Forward runner amendment 2 (16 Dec): the fixed-size and unmanaged comparison books. No network."""
import json
import tempfile
import unittest
from pathlib import Path

import forward as fw

H, D = fw.HOUR, fw.DAY
T = fw.T0


def snap(t, mark):
    return {"t": t + 60, "quotes": {s: {"mark": mark, "best_bid": mark * 0.99, "best_ask": mark * 1.01}
                                    for s in ("C-1", "P-1", "C-2", "P-2")}}


class TestBooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        out = Path(self.tmp.name)
        names = ("OUT", "LEDGER", "STATE", "snapshot_at", "market", "health_state", "Engine")
        self.saved = {n: getattr(fw, n) for n in names}
        self.ec = (fw.ec.choose, fw.ec.assess)
        fw.OUT, fw.LEDGER, fw.STATE = out, out / "ledger.jsonl", out / "state.json"
        fw.market = lambda t: {t: 45000.0, T: 45000.0}
        sym = {fw.BOTS[0]["name"]: "1", fw.BOTS[1]["name"]: "2"}
        fw.ec.choose = lambda sn, spec: {"C": (46000, "C-" + sym[spec["name"]]), "P": (44000, "P-" + sym[spec["name"]]),
                                         "settle": T + 5 * D}
        fw.ec.assess = lambda *a, **k: {"total_cost_usd": 0.0, "assumed_cost_usd": 0.0}

        class Eng:
            def __init__(self, und): pass
            def assess(self, *a): return {"decision": "APPROVE", "expected_pnl": 1.0}
        fw.Engine = Eng
        self.s = fw.load_state(); self.s.update(marked=[], missed=[])

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(fw, n, v)
        fw.ec.choose, fw.ec.assess = self.ec
        self.tmp.cleanup()

    def rows(self):
        return [json.loads(x) for x in fw.LEDGER.read_text().splitlines()]

    def test_fixed_books_enter_when_sentinel_is_locked(self):
        fw.snapshot_at = lambda t, slack=20 * 60: snap(t, 1000.0)
        fw.health_state = lambda und, t: {"health": 20.0, "locked": True, "watch": 0}
        self.assertTrue(fw.decide(T, self.s, T + 7 * 60))
        size = {(r["book"], r["bot"]): r["size"] for r in self.rows() if r.get("action") == "enter"}
        for b in fw.BOTS:
            self.assertEqual(size[("bots", b["name"])], 0.0)
            self.assertEqual(size[("v2_shadow", b["name"])], 0.0)
            self.assertEqual(size[("fixed_022", b["name"])], 0.22)
            self.assertEqual(size[("unmanaged", b["name"])], 1.0)
            self.assertIsNone(self.s["bots"][b["name"]]["pending"])
            self.assertEqual(self.s["fixed_022"][b["name"]]["pending"]["size"], 0.22)

    def test_stop_rules_per_book(self):
        sizes = {"bots": 1.0, "v2_shadow": 1.0, "fixed_022": 0.22, "unmanaged": 1.0}
        for bn, sz in sizes.items():
            b = self.s[bn][fw.BOTS[0]["name"]]
            b["legs"] = [{"sym": s, "kind": s[0], "K": 45000, "settle": T + 5 * D, "qty": -sz, "last": 1000.0} for s in ("C-1", "P-1")]
            b["cash"] = fw.SLEEVE + sz * 2000.0
        fw.snapshot_at = lambda t, slack=20 * 60: snap(t, 6000.0)        # loss 10,000 x size: 11% of the sleeve at 0.22
        fw.mark_hour(T + H, self.s)
        stopped = {bn: self.s[bn][fw.BOTS[0]["name"]]["stopped"] for bn in sizes}
        self.assertEqual(stopped, {"bots": True, "v2_shadow": True, "fixed_022": True, "unmanaged": False})
        mark = [r for r in self.rows() if r["event"] == "mark"][-1]
        self.assertEqual(set(fw.BOOKS) <= set(mark), True)

    def test_plain_stop_holds_for_a_small_loss(self):
        b = self.s["fixed_022"][fw.BOTS[0]["name"]]
        b["legs"] = [{"sym": s, "kind": s[0], "K": 45000, "settle": T + 5 * D, "qty": -0.22, "last": 1000.0} for s in ("C-1", "P-1")]
        b["cash"] = fw.SLEEVE + 0.22 * 2000.0
        fw.snapshot_at = lambda t, slack=20 * 60: snap(t, 4000.0)        # loss 1,320 = 6.6%: a scaled stop would fire, plain must not
        fw.mark_hour(T + H, self.s)
        self.assertFalse(b["stopped"])


if __name__ == "__main__":
    unittest.main()
