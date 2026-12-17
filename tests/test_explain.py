"""Explain button: facts are checked, the model never adds a number, the template always works, the key stays hidden."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
TMP = tempfile.mkdtemp(prefix="sentinel-explain-")
for n in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "SENTINEL_GEMINI_MODEL", "SENTINEL_HOSTED"):
    os.environ.pop(n, None)
os.environ["SENTINEL_GOOGLE_ENV_FILE"] = os.path.join(TMP, "no-such-google.env")   # never the real file
import explain  # noqa: E402

FAKE_KEY = "test-google-key-not-real-0123456789"
FACTS = {"book": "live Delta quotes, hypothetical book", "budget": 1500, "stress": 875,
         "stress_set": "BTC -5% and +5%, each with IV +10 pts", "over_budget": False, "sum_alone": 875,
         "bots": [{"bot": "Strangle 7d", "alone": 875, "share_pct": 100}],
         "order": {"bot": "Straddle 3d", "requested_btc": 1.0, "rules_btc": 0.58, "final_btc": 0.58, "decision": "REDUCE",
                   "decided_by": "rules", "stress_alone": 1082, "stress_with_book": 1957, "book_alone": 875},
         "ai": {"verdict": "APPROVE", "used": True, "implied_vol_pct": 60.6, "forecast_vol_pct": 58.9, "horizon_h": 72,
                "expected_pnl_per_btc": 153, "loss_prob_pct": 41, "paths": 10000, "health_locked": False}}


class Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data

    def json(self):
        return self._d


class FakeGemini:
    def __init__(self, text=None, code=200, models=("gemini-2.0-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite")):
        self.text, self.code, self.models, self.calls = text, code, models, []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append(("GET", url, dict(headers or {})))
        return Resp(200, {"models": [{"name": "models/" + m, "supportedGenerationMethods": ["generateContent"]}
                                     for m in self.models]})

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(("POST", url, dict(headers or {}), json))
        if self.code != 200:
            return Resp(self.code, {"error": {"message": "quota exceeded for key " + FAKE_KEY}})
        return Resp(200, {"candidates": [{"content": {"parts": [{"text": "thinking...", "thought": True},
                                                                  {"text": self.text}]}}]})


class Base(unittest.TestCase):
    def setUp(self):
        explain._state.update(model=None, last_call=0.0, cache={})
        explain.MIN_GAP_S = 0.0
        os.environ.pop("GEMINI_API_KEY", None)

    def tearDown(self):
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("SENTINEL_HOSTED", None)


class Facts(Base):
    def test_bad_facts_refused(self):
        for bad in (None, [], {"budget": 1}, {"budget": "x", "stress": 1}, {"budget": 1, "stress": float("nan")},
                    {"budget": 1, "stress": 2, "Bad-Key": 1}, {"budget": 1, "stress": 2, "l": list(range(20))}):
            with self.assertRaises(explain.Invalid, msg=repr(bad)):
                explain.check_facts(bad)

    def test_strings_cut_and_cleaned(self):
        f = explain.check_facts({"budget": 1, "stress": 2, "book": "a\nb" + "x" * 500})
        self.assertNotIn("\n", f["book"]); self.assertLessEqual(len(f["book"]), 120)


class NumberGuard(Base):
    def test_numbers_from_facts_pass(self):
        t = "The book alone loses $875 and the order alone $1,082; together $1,957 against a $1,500 budget, " \
            "so it is cut to 0.58 BTC. Implied vol is 60.6% against a 58.9% forecast over 72 hours."
        self.assertEqual(explain.stray_numbers(t, FACTS), [])

    def test_invented_number_caught(self):
        self.assertEqual(explain.stray_numbers("Your loss could reach $2,400.", FACTS), [2400.0])
        self.assertEqual(explain.stray_numbers("A 35% chance of loss.", FACTS), [35.0])
        self.assertEqual(explain.stray_numbers("It was cut to 1.5 BTC.", FACTS), [1.5])

    def test_advice_words_caught(self):
        self.assertEqual(explain.advice_words("This keeps the account inside the budget."), [])
        self.assertEqual(explain.advice_words("It is risk-free and you should buy more."), ["risk-free", "you should buy"])
        self.assertEqual(explain.advice_words("Sentinel guarantees you will profit."), ["guarantees", "will profit"])

    def test_small_counts_and_rounding_allowed(self):
        self.assertEqual(explain.stray_numbers("Two bots, 3 checks, $1,957.40 total, 61% implied vol.", FACTS), [])


class Template(Base):
    def test_template_uses_only_fact_numbers(self):
        t = explain.template(FACTS)
        self.assertIn("0.58 BTC", t); self.assertIn("$1,957", t); self.assertIn("$1,500", t)
        self.assertEqual(explain.stray_numbers(t, FACTS), [])

    def test_template_model_block(self):
        f = dict(FACTS, order=dict(FACTS["order"], decision="BLOCK", decided_by="model", final_btc=0),
                 ai=dict(FACTS["ai"], verdict="SKIP", implied_vol_pct=52.6, expected_pnl_per_btc=-61))
        t = explain.template(f)
        self.assertIn("SKIP", t); self.assertIn("blocks the order", t); self.assertIn("52.6%", t)

    def test_no_key_gives_template(self):
        r = explain.explain(FACTS)
        self.assertEqual(r["source"], "template"); self.assertIn("No Google AI key", r["note"])


class Gemini(Base):
    def test_good_answer_used_and_key_only_in_header(self):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        g = FakeGemini("Sentinel checked both bots together. The order would bring the loss to $1,957, over your "
                       "$1,500 budget, so it was cut to 0.58 BTC. The AI check approved it.")
        r = explain.explain(FACTS, session=g)
        self.assertEqual(r["source"], "gemini"); self.assertEqual(r["model"], "gemini-2.5-flash")
        self.assertNotIn("thinking", r["text"])
        for c in g.calls:
            self.assertNotIn(FAKE_KEY, c[1]); self.assertEqual(c[2].get("x-goog-api-key"), FAKE_KEY)
        self.assertNotIn(FAKE_KEY, str(r))

    def test_advice_answer_discarded(self):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        r = explain.explain(FACTS, session=FakeGemini("Sentinel cut it to 0.58 BTC, so this trade is risk-free."))
        self.assertEqual(r["source"], "template"); self.assertIn("risk-free", r["note"])

    def test_invented_number_discarded(self):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        r = explain.explain(FACTS, session=FakeGemini("You could lose $2,400 tomorrow."))
        self.assertEqual(r["source"], "template"); self.assertIn("2400", r["note"])
        self.assertEqual(explain.stray_numbers(r["text"], FACTS), [])

    def test_api_error_falls_back_without_leaking_key(self):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        r = explain.explain(FACTS, session=FakeGemini("x", code=429))
        self.assertEqual(r["source"], "template"); self.assertIn("429", r["note"])
        self.assertNotIn(FAKE_KEY, str(r))

    def test_cached(self):
        os.environ["GEMINI_API_KEY"] = FAKE_KEY
        g = FakeGemini("Sentinel cut the order to 0.58 BTC.")
        explain.explain(FACTS, session=g); explain.explain(FACTS, session=g)
        self.assertEqual(sum(1 for c in g.calls if c[0] == "POST"), 1)


class KeyFile(Base):
    def setUp(self):
        super().setUp()
        self.old = explain.KEY_FILE
        explain.KEY_FILE = Path(TMP) / "google.env"
        explain.KEY_FILE.write_text("# comment\nexport GEMINI_API_KEY='" + FAKE_KEY + "'\n")

    def tearDown(self):
        explain.KEY_FILE.unlink(missing_ok=True); explain.KEY_FILE = self.old
        super().tearDown()

    def test_owner_only_file_loads(self):
        os.chmod(explain.KEY_FILE, 0o600)
        self.assertEqual(explain.load_key(), (FAKE_KEY, "file"))

    def test_shared_file_ignored(self):
        os.chmod(explain.KEY_FILE, 0o644)
        k, src = explain.load_key()
        self.assertIsNone(k); self.assertIn("chmod 600", src)

    def test_hosted_never_reads_file(self):
        os.chmod(explain.KEY_FILE, 0o600); os.environ["SENTINEL_HOSTED"] = "1"
        self.assertEqual(explain.load_key(), (None, "none"))


if __name__ == "__main__":
    unittest.main()
