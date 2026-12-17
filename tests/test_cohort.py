import unittest

import cohort


class Cohort(unittest.TestCase):
    def test_measured_inputs_match_the_study(self):
        rows = {r["key"]: r for r in cohort.cohort()["rows"]}
        self.assertAlmostEqual(rows["P1"]["measured"]["fees_window_usd"], 613.8, places=1)
        self.assertAlmostEqual(rows["P2"]["measured"]["max_drawdown_pct"], 32.5, places=1)
        self.assertEqual(rows["P1"]["fees_vs_today_mean"], 0)
        self.assertTrue(rows["P4"]["post_hoc"])

    def test_seeded_and_repeatable(self):
        a, b = cohort.cohort(seed=5), cohort.cohort(seed=5)
        self.assertEqual([r["lifetime_fees_mean"] for r in a["rows"]], [r["lifetime_fees_mean"] for r in b["rows"]])

    def test_no_quit_rule_means_fee_rate_decides(self):
        # quit line at 95% and no churn: almost nobody leaves, so lifetime fees follow each rule's fee rate
        rows = {r["key"]: r for r in cohort.cohort(95, 0, 3, 1, 17, "flat")["rows"]}
        self.assertLess(rows["P3"]["lifetime_fees_mean"], rows["P1"]["lifetime_fees_mean"])

    def test_bad_inputs_refused(self):
        for kw in ({"quit_drawdown": "x"}, {"base_churn": "-1"}, {"horizon_months": "0"}, {"market": "bull"}):
            with self.assertRaises(cohort.Invalid):
                cohort.cohort(**kw)

    def test_sensitivity_covers_quit_lines(self):
        s = cohort.sensitivity()
        self.assertEqual([r["quit_drawdown_pct"] for r in s["rows"]], [20, 30, 40, 50, 60, 70])


if __name__ == "__main__":
    unittest.main()
