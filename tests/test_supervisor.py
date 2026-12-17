"""Portfolio supervisor (supervisor.py): pricing coherence, stress, admission sizing, reduce-only proposals, hedges,
validation and the break-even calculator. Uses the bundled historical presets, so it runs offline."""
import json
import math
import sys
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import supervisor as S  # noqa: E402

PRESETS = {p["id"]: p for p in json.loads((HERE / "data" / "supervisor_presets.json").read_text())}


def req(pid, **kw):
    p = PRESETS[pid]
    r = {"positions": json.loads(json.dumps(p["positions"])), "S0": p["S0"], "t0": p["t0"], "budget": 3000,
         "order": json.loads(json.dumps(p["order"])) if p["order"] else None}
    r.update(kw)
    return r


class Pricing(unittest.TestCase):
    def test_reproduces_logged_stress_of_the_audit_run(self):
        # stress under v3's admission pair equals what the audited continuous v3 run logged for that hour
        for pid, p in PRESETS.items():
            r = S.evaluate(req(pid, order=None))
            self.assertAlmostEqual(r["stress"], p["logged_stress"], delta=0.06, msg=pid)

    def test_portfolio_pnl_is_full_repricing(self):
        # U @ q equals repricing every leg directly in that scenario
        b = S.Book(PRESETS["crash_1dec"]["positions"], PRESETS["crash_1dec"]["S0"], PRESETS["crash_1dec"]["t0"], -0.03, 5, 6)
        scen = [(-0.10, 0.20), (0.07, -0.05)]
        U, _ = b.unit_pnl(scen)
        for s, (dS, dv) in enumerate(scen):
            direct = sum(p["qty"] * (S.bs(b.S * (1 + dS), p["K"], p["T"], max(S.IV_FLOOR, p["iv"] + dv), p["kind"]) - p["value"])
                         for p in b.pos)
            self.assertAlmostEqual(float(U[s] @ b.q), direct, places=6)

    def test_per_bot_loss_sums_to_binding_scenario_loss(self):
        # receipts quote each bot's signed part of the loss in the scenario that sets the stress: one entry per bot, sum = stress
        for pid in ("admit_27oct", "crash_1dec"):
            r = S.evaluate(req(pid))
            bots = {x["bot"] for x in PRESETS[pid]["positions"]}
            got = r["per_bot_loss"]
            self.assertEqual(sorted(x["bot"] for x in got), sorted(bots), pid)
            self.assertAlmostEqual(sum(x["loss_usd"] for x in got), r["stress"], delta=0.01, msg=pid)
            self.assertAlmostEqual(sum(x["share_pct"] for x in got), 100.0, delta=0.2, msg=pid)
        self.assertEqual(S.evaluate(req("admit_27oct"))["order"]["allowed"], 0.931)   # the order answer is unchanged

    def test_unsolvable_iv_is_flagged_not_silent(self):
        r = S.evaluate(req("worst_30oct"))
        self.assertTrue(any("not solvable" in f for f in r["flags"]))

    def test_grid_shape_and_worst(self):
        r = S.evaluate(req("crash_1dec"))
        g = r["grid"]
        self.assertEqual((len(g["pnl"]), len(g["pnl"][0])), (5, 9))
        self.assertAlmostEqual(-min(min(row) for row in g["pnl"]), g["worst"], places=1)
        self.assertTrue(g["unbounded_upside_loss"])           # net short calls

    def test_empty_book(self):
        r = S.evaluate({"positions": [], "S0": 50000, "t0": 1797000000, "budget": 1000})
        self.assertEqual(r["stress"], 0.0)
        self.assertNotIn("proposals", r)


class Admission(unittest.TestCase):
    def test_cross_bot_reduce(self):
        # each fits alone, together they do not: REDUCE, and the allowed size fits exactly
        r = S.evaluate(req("admit_27oct"))
        o = r["order"]
        self.assertLessEqual(r["stress"], 3000)
        self.assertLessEqual(o["stress_alone"], 3000)
        self.assertGreater(o["stress_full"], 3000)
        self.assertEqual(o["decision"], "REDUCE")
        self.assertLessEqual(o["stress_at_allowed"], 3000 + 1e-6)
        self.assertAlmostEqual(o["allowed"] / S.INC, round(o["allowed"] / S.INC), places=6)
        # one more contract would not fit
        r2 = S.evaluate(req("admit_27oct", order=dict(req("admit_27oct")["order"], qty=round(o["allowed"] + S.INC, 3))))
        self.assertNotEqual(r2["order"]["decision"], "APPROVE")
        # v3 itself admitted 0.9 BTC in 0.1 steps: consistent with the finer answer
        self.assertTrue(0.9 <= o["allowed"] < 1.0)

    def test_budget_monotone(self):
        sizes = [S.evaluate(req("admit_27oct", budget=b))["order"]["allowed"] for b in (1000, 1500, 2000, 3000, 6000)]
        self.assertEqual(sizes, sorted(sizes))
        self.assertEqual(S.evaluate(req("admit_27oct", budget=1000))["order"]["decision"], "BLOCK")
        self.assertEqual(S.evaluate(req("admit_27oct", budget=10000))["order"]["decision"], "APPROVE")

    def test_alternatives_fit_or_are_marked(self):
        o = S.evaluate(req("admit_27oct"))["order"]
        for a in o["alternatives"]:
            self.assertEqual(a["fits"], a["stress_after"] <= 3000 + 1e-6, a["name"])


class Proposals(unittest.TestCase):
    def test_reduce_only_and_restores_budget(self):
        r = S.evaluate(req("worst_30oct"))
        q0 = [p["qty"] for p in r["positions"]]
        self.assertGreater(r["stress"], 3000)
        self.assertIsNotNone(r["recommended"])
        for p in r["proposals"]:
            for a, b in zip(q0, p["qty_after"]):
                self.assertLessEqual(abs(b), abs(a) + 1e-9)          # never grows
                self.assertGreaterEqual(a * b, -1e-12)               # never flips
                self.assertAlmostEqual(b / S.INC, round(b / S.INC), places=5)   # whole contracts
            if not p["infeasible"]:
                # independent check: reprice the proposed book from scratch
                pos = [dict(x, qty=q) for x, q in zip(req("worst_30oct")["positions"], p["qty_after"])]
                again = S.evaluate(req("worst_30oct", positions=pos))
                self.assertLessEqual(again["stress"], 3000 + 1e-6)
        rec = next(p for p in r["proposals"] if p["name"] == r["recommended"])
        self.assertEqual(rec["contracts_closed"], min(p["contracts_closed"] for p in r["proposals"] if not p["infeasible"]))

    def test_hedge_is_recognised(self):
        base = req("worst_30oct")
        d = S.evaluate(base)["delta_btc"]
        hedge = {"id": "perp", "bot": "Hedge", "type": "perp", "qty": -round(d, 3), "sym": "BTCUSD perp"}
        r = S.evaluate(dict(base, positions=base["positions"] + [hedge], budget=1500))
        i = len(base["positions"])
        self.assertIn("BTCUSD perp", r["hedges"])
        self.assertGreater(r["positions"][i]["stress_if_closed"], r["stress"])
        close = next(p for p in r["proposals"] if p["name"] == "Close only BTCUSD perp")
        self.assertTrue(close["infeasible"])
        self.assertGreater(close["stress_after"], r["stress"])            # closing the hedge raises stress
        rec = next(p for p in r["proposals"] if p["name"] == r["recommended"])
        self.assertLessEqual(rec["stress_after"], 1500 + 1e-6)
        self.assertNotEqual(rec["qty_after"][i], 0.0)                      # never closed outright

    def test_infeasible_when_nothing_may_be_cut(self):
        base = req("worst_30oct")
        pos = [dict(p, reducible=False) for p in base["positions"]]
        r = S.evaluate(dict(base, positions=pos))
        self.assertIsNone(r["recommended"])
        self.assertTrue(any("No reduce-only proposal" in x for x in r["explain"]))


class Validation(unittest.TestCase):
    def test_bad_inputs(self):
        for bad in [dict(budget=-5), dict(budget="x"), dict(market={"move_pct": 90}),
                    dict(positions=[{"type": "option", "kind": "X", "K": 1, "settle": 1.8e9, "mark": 1, "qty": 1}]),
                    dict(positions=[{"type": "swap", "qty": 1}]), dict(stress={"set": "nope"})]:
            with self.assertRaises(S.Invalid, msg=bad):
                S.evaluate(req("crash_1dec", **bad))

    def test_quantity_rounds_to_contracts(self):
        pos = S.clean_positions([{"type": "perp", "qty": 0.12345}])
        self.assertAlmostEqual(pos[0]["qty"], 0.123, places=9)


class ReviewFixes(unittest.TestCase):
    """Regressions from the 17 Dec adversarial review."""
    def test_sell_entry_cost_uses_the_bid(self):
        legs = [{"kind": "C", "K": 80000, "settle": PRESETS["admit_27oct"]["t0"] + 72 * 3600, "mark": 1000.0, "bid": 980.0,
                 "ask": 1004.0, "sym": "C-test"}]
        r = S.evaluate(req("admit_27oct", order={"bot": "x", "qty": 1, "legs": legs}))
        fee = min(S.OPT_TAKER * PRESETS["admit_27oct"]["S0"], S.OPT_PREM * 1000.0)
        # sold at the bid: 20 from mark (not the ask's 4), plus the fee; value ~ mark because the IV solves from the mark
        self.assertAlmostEqual(r["order"]["entry_cost_per_btc"], 20.0 + fee, delta=0.5)

    def test_order_leg_with_unsolvable_iv_is_flagged(self):
        o = json.loads(json.dumps(PRESETS["admit_27oct"]["order"]))
        o["legs"][0]["mark"] = 0.0001
        r = S.evaluate(req("admit_27oct", order=o))
        self.assertTrue(any(x.startswith("New order") and "not solvable" in x for x in r["flags"]))

    def test_expired_order_leg_is_rejected(self):
        o = json.loads(json.dumps(PRESETS["admit_27oct"]["order"]))
        o["legs"][0]["settle"] = PRESETS["admit_27oct"]["t0"] - 3600
        with self.assertRaises(S.Invalid):
            S.evaluate(req("admit_27oct", order=o))

    def test_request_rounds_down_to_whole_contracts(self):
        for qty in (0.0015, 0.0025, 1.2345):
            o = dict(json.loads(json.dumps(PRESETS["admit_27oct"]["order"])), qty=qty)
            r = S.evaluate(req("admit_27oct", order=o, budget=1e6))["order"]
            self.assertEqual(r["decision"], "APPROVE", qty)
            self.assertLessEqual(r["allowed"], qty + 1e-12)
            self.assertAlmostEqual(r["requested"], math.floor(qty / S.INC + 1e-9) * S.INC)

    def test_order_that_lowers_stress_is_not_blocked_on_an_over_budget_book(self):
        p = PRESETS["worst_30oct"]
        shorts = [x for x in p["positions"] if x["qty"] < 0][:2]
        legs = [dict({k: x[k] for k in ("kind", "K", "settle", "mark", "bid", "ask", "sym") if k in x}, side="buy") for x in shorts]
        r = S.evaluate(req("worst_30oct", order={"bot": "buyback", "qty": 0.3, "legs": legs}))
        self.assertGreater(r["stress"], 3000)
        o = r["order"]
        self.assertNotEqual(o["decision"], "BLOCK")
        self.assertLess(o["stress_at_allowed"], r["stress"])

    def test_wrong_json_shapes_are_clean_errors(self):
        for bad in ({"market": [1]}, {"stress": "grid"}, {"order": "x"}, {"order": {"qty": 1, "legs": [1]}}):
            with self.assertRaises(S.Invalid, msg=str(bad)):
                S.evaluate(req("crash_1dec", **bad))

    def test_make_room_merge_allows_a_full_book(self):
        p = PRESETS["admit_27oct"]
        base = p["positions"][0]
        pos = [dict(base, id=f"p{i}", qty=-0.05) for i in range(15)]
        r = S.evaluate(req("admit_27oct", positions=pos, budget=1500))
        self.assertIn("alternatives", r["order"])


class StaleQuotes(unittest.TestCase):
    """Live books fail closed: quotes older than the limit hold new risk; reduce-only exits stay allowed."""
    def setUp(self):
        self.r = req("admit_27oct")
        self.fresh = S.evaluate(self.r)["order"]

    def test_fresh_quotes_unchanged(self):
        r = dict(self.r, quotes_max_age_s=1800)
        o = S.evaluate(r, now=self.r["t0"] + 600)["order"]
        self.assertEqual((o["decision"], o["allowed"]), (self.fresh["decision"], self.fresh["allowed"]))
        self.assertNotIn("stale_quotes", o)

    def test_stale_quotes_hold_new_risk(self):
        r = dict(self.r, quotes_max_age_s=1800)
        d = S.evaluate(r, now=self.r["t0"] + 3600)
        o = d["order"]
        self.assertEqual((o["decision"], o["allowed"]), ("HOLD", 0.0))
        self.assertEqual(o["stale_quotes"]["decision_if_fresh"], self.fresh["decision"])
        self.assertEqual(o["stale_quotes"]["allowed_if_fresh"], self.fresh["allowed"])
        self.assertEqual(o["stale_quotes"]["age_s"], 3600)
        self.assertIn("60 min old", o["why"][0])
        self.assertTrue(all(a.get("held") for a in o["alternatives"] if a["size"] > 0))
        self.assertFalse(any(a.get("held") for a in o["alternatives"] if a["size"] == 0))
        self.assertTrue(any("stale" in f for f in d["flags"]))
        self.assertEqual(d["quotes_age_s"], 3600)

    def test_no_limit_means_no_check(self):
        o = S.evaluate(self.r, now=self.r["t0"] + 10 * 86400)["order"]
        self.assertEqual(o["decision"], self.fresh["decision"])

    def test_bad_limit_rejected(self):
        for bad in (0, -5, "x", 10 ** 9):
            with self.assertRaises(S.Invalid):
                S.evaluate(dict(self.r, quotes_max_age_s=bad))


class Breakeven(unittest.TestCase):
    def test_math(self):
        r = S.breakeven(254.0, 35.0, 6, 12, 1000)
        self.assertAlmostEqual(r["lifetime_without"], 1524.0)
        self.assertAlmostEqual(r["lifetime_with"], 420.0)
        self.assertAlmostEqual(r["breakeven_months_with"], round(1524 / 35, 1))
        self.assertAlmostEqual(r["required_extra_months"], round(1524 / 35 - 6, 1))
        self.assertAlmostEqual(r["net_total"], (420 - 1524) * 1000)
        self.assertEqual(r["verdict"], "does not recover")
        be = S.breakeven(254.0, 35.0, 6, 1524 / 35, 1000)               # at break-even the lifetimes match
        self.assertAlmostEqual(be["net_per_trader"], 0.0, places=6)

    def test_rejects_bad(self):
        with self.assertRaises(S.Invalid):
            S.breakeven(0, 35, 6, 12, 10)


if __name__ == "__main__":
    unittest.main()


class HedgeTest(unittest.TestCase):
    def test_wing_hedge_keeps_full_size_within_budget(self):
        r = S.evaluate(req("admit_27oct"))["order"]
        self.assertEqual(r["decision"], "REDUCE")                       # the primary answer is unchanged
        w = r["hedge_wings"]
        self.assertGreater(w["size"], r["allowed"])                     # a hedge keeps more size than shrinking
        self.assertLessEqual(w["stress_after"], 3000 + 1e-6)            # and fits the budget
        self.assertTrue(all(x["model_price"] > 0 for x in w["legs"]))
        kinds = sorted(x["kind"] for x in w["legs"])
        self.assertEqual(kinds, ["C", "P"])                             # one wing per sold leg
        alt = [a for a in r["alternatives"] if a.get("hedge_legs")]
        self.assertEqual(len(alt), 1)
        self.assertTrue(alt[0]["fits"])

    def test_no_hedge_when_order_already_fits(self):
        q = req("admit_27oct"); q["order"]["qty"] = 0.5
        r = S.evaluate(q)["order"]
        self.assertEqual(r["decision"], "APPROVE")
        self.assertNotIn("hedge_wings", r)
        self.assertNotIn("hedge", r)

