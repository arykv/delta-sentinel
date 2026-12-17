"""Trade Quality Engine sanity checks on synthetic data (no study window is used)."""
import math
import unittest

import numpy as np

import tqe


def synthetic_und(vol=0.5, days=300, seed=1):
    rng = np.random.default_rng(seed)
    t0 = 1_700_000_000 - 1_700_000_000 % 3600
    r = rng.normal(0, vol / math.sqrt(8760), days * 24)
    c = 50_000 * np.exp(np.cumsum(r))
    return {t0 + 3600 * k: float(x) for k, x in enumerate(c)}


class TestTQE(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.und = synthetic_und()
        cls.eng = tqe.Engine(cls.und)
        cls.t = sorted(cls.und)[-200]
        cls.S = cls.und[cls.t]

    def straddle(self, iv, hours=72):
        T = hours / 8760
        return tuple((k, self.S, float(tqe._bs_vec(np.array(self.S), self.S, np.array(T), iv, k))) for k in "CP")

    def test_rich_premium_is_approved(self):
        q = self.eng.assess(self.t, self.S, self.straddle(1.5), self.t + 72 * 3600)
        self.assertEqual(q["decision"], "APPROVE", q)
        self.assertGreater(q["expected_pnl"], 0)

    def test_cheap_premium_is_skipped(self):
        q = self.eng.assess(self.t, self.S, self.straddle(0.1), self.t + 72 * 3600)
        self.assertEqual(q["decision"], "SKIP", q)
        self.assertLessEqual(q["expected_pnl"], 0)

    def test_unreliable_data_is_skipped(self):
        q = self.eng.assess(self.t, self.S, self.straddle(0.6, 10), self.t + 10 * 3600)
        self.assertEqual(q["decision"], "SKIP")
        self.assertIn("unreliable", q["reason"])

    def test_no_lookahead(self):
        """Changing prices after t must not change the decision at t."""
        und2 = {k: (v * 1.3 if k > self.t else v) for k, v in self.und.items()}
        a = self.eng.assess(self.t, self.S, self.straddle(0.6), self.t + 72 * 3600)
        b = tqe.Engine(und2).assess(self.t, self.S, self.straddle(0.6), self.t + 72 * 3600)
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
