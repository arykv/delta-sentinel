"""Plain-English explanation of what Sentinel decided, from the numbers it already computed.

The language model only words the explanation. It never makes or changes a decision, and an explanation that
contains a number not present in the facts is replaced by a fixed template. Without a key, or when the call fails,
the template is used and the response says so.

Key: GEMINI_API_KEY (or GOOGLE_API_KEY) in the environment; otherwise ~/.sentinel/google.env if only its owner can
read it. A hosted copy never reads that file. The key is sent only in a request header, never in a URL, a log or a
response.
"""
import hashlib
import json
import math
import os
import re
import threading
import time
from pathlib import Path

import requests

API = "https://generativelanguage.googleapis.com/v1beta"
KEY_NAMES = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
KEY_FILE = Path(os.environ.get("SENTINEL_GOOGLE_ENV_FILE") or Path.home() / ".sentinel" / "google.env")
FALLBACK_MODEL = "gemini-2.5-flash"
TIMEOUT_S, MIN_GAP_S, MAX_FACTS_BYTES = 20, 2.0, 4096

SYSTEM = """You explain Delta Sentinel's decision to a crypto options trader in plain English.
Delta Sentinel is a risk supervisor for a trader who runs several trading bots. It prices all the bots' positions
together, tests the combined loss in a stress scenario, and compares it with the trader's loss budget. When a bot asks
to open a trade, Sentinel approves it, reduces it to the largest size that fits, or blocks it. A frozen AI volatility
model (a ridge-regression forecast feeding 10,000 simulated price paths) also checks whether the option premium pays
for the volatility it forecasts; if not, it says SKIP and the order is blocked. When the book is over budget, Sentinel
proposes reduce-only fixes.

Rules:
- Use only the facts in the JSON you are given. Every number you write must appear in the facts; you may drop cents.
- Do not do arithmetic that produces a new number. Do not predict prices or promise outcomes. No trading advice.
- 3 to 5 short sentences, plain text, no markdown, no bullet points, no headings.
- Say what Sentinel checked, what it decided, and why, in words a non-expert understands."""

_state = {"model": None, "last_call": 0.0, "cache": {}}
_lock = threading.Lock()


class Invalid(ValueError):
    pass


def load_key():
    """(key or None, source). Environment first; the file only on a local copy and only if owner-only."""
    for n in KEY_NAMES:
        if os.environ.get(n):
            return os.environ[n].strip(), "environment"
    if os.environ.get("SENTINEL_HOSTED"):
        return None, "none"
    try:
        mode = KEY_FILE.stat().st_mode
    except OSError:
        return None, "none"
    if mode & 0o077:
        return None, f"ignored {KEY_FILE.name}: other users can read it (run chmod 600 on it)"
    for line in KEY_FILE.read_text().splitlines():
        name, eq, v = line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        if eq and name in KEY_NAMES and v.strip().strip("'\""):
            return v.strip().strip("'\""), "file"
    return None, f"{KEY_FILE.name} has no {KEY_NAMES[0]} line"


# ---------- facts ----------
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def sanitize(x, depth=0):
    """Allow only small JSON: dicts with snake_case keys, lists of up to 8 items, short strings, finite numbers."""
    if depth > 3:
        raise Invalid("facts nested too deeply")
    if isinstance(x, bool) or x is None:
        return x
    if isinstance(x, (int, float)):
        if not math.isfinite(x) or abs(x) > 1e9:
            raise Invalid("facts contain a number out of range")
        return x
    if isinstance(x, str):
        return re.sub(r"[\x00-\x1f\x7f]", " ", x)[:120]
    if isinstance(x, list):
        if len(x) > 8:
            raise Invalid("facts list too long")
        return [sanitize(v, depth + 1) for v in x]
    if isinstance(x, dict):
        if len(x) > 24:
            raise Invalid("facts object too large")
        out = {}
        for k, v in x.items():
            if not isinstance(k, str) or not _KEY_RE.match(k):
                raise Invalid("facts keys must be short snake_case names")
            out[k] = sanitize(v, depth + 1)
        return out
    raise Invalid("facts must be JSON")


def check_facts(f):
    if not isinstance(f, dict):
        raise Invalid("facts must be an object")
    f = sanitize(f)
    for k in ("budget", "stress"):
        if not isinstance(f.get(k), (int, float)) or isinstance(f.get(k), bool):
            raise Invalid(f"facts.{k} must be a number")
    if len(json.dumps(f)) > MAX_FACTS_BYTES:
        raise Invalid("facts too large")
    return f


# ---------- number guard ----------
_NUM = re.compile(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?")


def _nums_in(text):
    out = []
    for m in _NUM.finditer(text):
        try:
            out.append(float(m.group().replace(",", "")))
        except ValueError:
            pass
    return out


def fact_numbers(f):
    vals = set()

    def walk(x):
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            vals.add(abs(float(x)))
        elif isinstance(x, str):
            vals.update(_nums_in(x))
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
    walk(f)
    return vals


def stray_numbers(text, f):
    """Numbers in text that are not in the facts (dropping cents or rounding to one decimal is allowed)."""
    allowed = fact_numbers(f)
    bad = []
    for x in _nums_in(text):
        if x <= 10 and x == int(x):
            continue                                    # small counts: "two bots", "3 days"
        if not any(abs(x - a) <= 1e-9 + 0.005 * a or (a >= 10 and abs(x - a) < 1)
                   or x in (round(a), round(a, 1), round(a, 2)) for a in allowed):
            bad.append(x)
    return bad


# Words a risk explanation must never use: advice, promises, or safety claims Sentinel cannot back.
_ADVICE = re.compile(r"\b(you should (buy|sell|trade|enter|open)|we recommend (buying|selling)|guarantee[sd]?|risk[- ]free|"
                     r"no risk|can(?:not|'t) lose|will (profit|make money|win)|sure (profit|bet|thing)|safe bet|"
                     r"protects? you|prevents? (all )?loss(es)?)\b", re.I)


def advice_words(text):
    """Phrases that would turn a risk explanation into advice or a promise."""
    return sorted({m.group(0).lower() for m in _ADVICE.finditer(text)})


# ---------- fixed template (always available, never invented) ----------
def _usd(x):
    return ("-$" if x < 0 else "$") + f"{abs(x):,.0f}"


def template(f):
    s = []
    s.append(f"Sentinel prices every bot's positions together and checks the combined loss in the stress test"
             f"{' (' + f['stress_set'] + ')' if f.get('stress_set') else ''} against your {_usd(f['budget'])} budget.")
    over = f.get("over_budget", f["stress"] > f["budget"])
    s.append(f"Right now the whole book would lose {_usd(f['stress'])} in that test, which is "
             f"{'over' if over else 'within'} your budget.")
    bots = [b for b in f.get("bots") or [] if isinstance(b, dict) and isinstance(b.get("alone"), (int, float))]
    if len(bots) > 1:
        parts = [f"{b.get('bot', 'a bot')} {_usd(b['alone'])}" for b in bots[:3]]
        same = isinstance(f.get("sum_alone"), (int, float)) and f["sum_alone"] - f["stress"] <= 1
        s.append(f"Priced alone the bots would lose {', '.join(parts)}; together they lose {_usd(f['stress'])}, "
                 + ("because they lose in the same scenario." if same else "because some positions offset each other."))
    o = f.get("order") if isinstance(f.get("order"), dict) else None
    ai = f.get("ai") if isinstance(f.get("ai"), dict) else None
    if o:
        s.append(f"{o.get('bot', 'A bot')} asked to sell {o.get('requested_btc')} BTC: on its own that loses "
                 f"{_usd(o.get('stress_alone', 0))} in the test, and on top of the book the total is "
                 f"{_usd(o.get('stress_with_book', 0))}.")
        d, by = o.get("decision"), o.get("decided_by")
        if d == "BLOCK" and by == "model" and ai:
            s.append(f"The AI check says SKIP: the option is priced at {ai.get('implied_vol_pct')}% implied volatility, "
                     f"but the model forecasts {ai.get('forecast_vol_pct')}% and expects {_usd(ai.get('expected_pnl_per_btc', 0))} "
                     f"per BTC after costs, so Sentinel blocks the order.")
        elif d == "BLOCK" and by == "health":
            s.append("Market health has locked new entries after an unusual move, so Sentinel blocks the order.")
        elif d == "BLOCK":
            s.append("Even the smallest size would break the budget, so Sentinel blocks the order.")
        elif d == "REDUCE":
            s.append(f"That breaks the budget, so Sentinel cuts the order to {o.get('final_btc')} BTC, the largest size "
                     f"that fits.")
        else:
            s.append("That fits the budget, so Sentinel approves the full size.")
        if ai and d != "BLOCK":
            s.append(f"The AI check {'approves' if ai.get('verdict') == 'APPROVE' else 'says SKIP'}: implied volatility "
                     f"{ai.get('implied_vol_pct')}% against a forecast of {ai.get('forecast_vol_pct')}%"
                     + ("." if ai.get("used", True) else ", but it is switched off, so the rules alone decide."))
    fx = f.get("fix") if isinstance(f.get("fix"), dict) else None
    if fx:
        s.append(f"To get back within budget, the recommended fix is \"{fx.get('name')}\": close "
                 f"{fx.get('contracts_closed')} contracts for about {_usd(fx.get('cost', 0))}, which brings the loss to "
                 f"{_usd(fx.get('stress_after', 0))}.")
    elif not o and not over:
        s.append("No action is needed; Sentinel keeps re-checking as prices move.")
    return " ".join(s)


# ---------- Gemini ----------
def _scrub(msg, key):
    return msg.replace(key, "[key]") if key else msg


def pick_model(key, session=requests):
    """SENTINEL_GEMINI_MODEL, else the newest stable Flash model this key can use, else a fixed fallback."""
    if os.environ.get("SENTINEL_GEMINI_MODEL"):
        return os.environ["SENTINEL_GEMINI_MODEL"]
    if _state["model"]:
        return _state["model"]
    try:
        r = session.get(f"{API}/models", headers={"x-goog-api-key": key}, params={"pageSize": 200}, timeout=TIMEOUT_S)
        names = [m["name"].split("/", 1)[-1] for m in r.json().get("models", [])
                 if "generateContent" in (m.get("supportedGenerationMethods") or [])]
        stable = []
        for n in names:
            m = re.fullmatch(r"gemini-(\d+(?:\.\d+)?)-flash", n)
            if m:
                stable.append((float(m.group(1)), n))
        pick = max(stable)[1] if stable else ("gemini-flash-latest" if "gemini-flash-latest" in names else None)
    except Exception:
        pick = None
    _state["model"] = pick or FALLBACK_MODEL
    return _state["model"]


def ask_gemini(facts, key, session=requests):
    model = pick_model(key, session)
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": "Facts (JSON):\n" + json.dumps(facts, indent=1)}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048}}
    r = session.post(f"{API}/models/{model}:generateContent", headers={"x-goog-api-key": key}, json=body,
                     timeout=TIMEOUT_S)
    if r.status_code != 200:
        try:
            msg = r.json().get("error", {}).get("message", "")
        except Exception:
            msg = ""
        raise RuntimeError(f"Gemini returned HTTP {r.status_code}" + (f": {msg[:160]}" if msg else ""))
    d = r.json()
    cands = d.get("candidates") or []
    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
    text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
    if not text:
        reason = (cands[0].get("finishReason") if cands else None) or (d.get("promptFeedback") or {}).get("blockReason")
        raise RuntimeError(f"Gemini returned no text ({reason or 'empty'})")
    return model, re.sub(r"[*#`]", "", text)


def explain(facts, session=requests):
    """{'ok', 'text', 'source': 'gemini'|'template', 'model'?, 'note'?}. Raises Invalid on bad facts."""
    f = check_facts(facts)
    tmpl = template(f)
    key, src = load_key()
    if not key:
        note = "No Google AI key on this server, so the fixed template is shown." if src == "none" else src + "."
        return {"ok": True, "text": tmpl, "source": "template", "note": note}
    h = hashlib.sha256(json.dumps(f, sort_keys=True).encode()).hexdigest()
    with _lock:
        if h in _state["cache"]:
            return _state["cache"][h]
        wait = max(0.0, MIN_GAP_S - (time.time() - _state["last_call"]))   # at most one call every 2 s
        _state["last_call"] = time.time() + wait
    time.sleep(wait)
    try:
        model, text = ask_gemini(f, key, session)
    except Exception as e:
        return {"ok": True, "text": tmpl, "source": "template",
                "note": "Gemini unavailable (" + _scrub(str(e), key)[:200] + "); the fixed template is shown."}
    bad = stray_numbers(text, f)
    said = advice_words(text)
    if said:
        out = {"ok": True, "text": tmpl, "source": "template", "model": model,
               "note": "Gemini's wording used advice or promise language (" + ", ".join(said[:3])
                       + "), so it was discarded and the fixed template is shown."}
    elif bad:
        out = {"ok": True, "text": tmpl, "source": "template", "model": model,
               "note": "Gemini's wording used a number that is not in Sentinel's calculation ("
                       + ", ".join(f"{x:g}" for x in bad[:3]) + "), so it was discarded and the fixed template is shown."}
    else:
        out = {"ok": True, "text": text, "source": "gemini", "model": model,
               "note": "Worded by Google Gemini from Sentinel's numbers; every number was checked against the calculation and no advice or promise words were used."}
    with _lock:
        _state["cache"][h] = out
        if len(_state["cache"]) > 100:
            _state["cache"].pop(next(iter(_state["cache"])))
    return out
