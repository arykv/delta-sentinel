"""Break it: N synthetic bot signals, about 15% of them faulty, through the real pre-trade check.

GET /api/v1/benchmark?n=1000&seed=7, or `python benchmark.py 1000 7`.

The signals are synthetic: a seeded generator writes them, so the same seed gives the same signals and the same
decisions (only the timings change). Every check is real: each signal goes to precheck.precheck(), the same function
POST /api/v1/precheck runs, in this process, and its exceptions are mapped to HTTP codes exactly as server.py maps
them (Conflict -> 409, a refused request -> 400 with BLOCK). Nothing is sent to Delta.

Accounts: two books from data/supervisor_presets.json (the books the Portfolio tab uses, rebuilt from the audited v3
run): 27 Oct 2026 12:00 UTC with a $3,000 stress budget (the API doc's example) and 1 Dec 2026 15:00 UTC (crash week)
with a $4,000 budget. The budgets are this benchmark's setting. Order legs are the strikes those bots hold in that
book, at the recorded marks; the sizes, timing and faults are synthetic. Each signal is checked against its account's
book as recorded; the orders of one burst are checked one after another, each seeing the fills the earlier ones got.

Fault types (each must be caught):
  duplicate_retry    the bot resends a signal: same signal_id, same body. Must get the identical answer and must not
                     become a second order (the answer is marked replayed, or allows nothing).
  conflicting_retry  same signal_id, different body (the size doubled). Must be refused: HTTP 409, nothing sent.
  stale_signal       signal_ts 45 s to 15 min old (limit 30 s). Must be BLOCK.
  fat_finger         10x the bot's normal size. Must be cut (REDUCE) or BLOCK, within the budget.
  burst_over_budget  three orders that each fit the budget alone but together do not. Sentinel must leave the account
                     within budget after the burst, by reducing or blocking the later ones.
  malformed          a broken body (missing order, text for a size, no legs, unknown option kind, negative budget,
                     ...). Must be refused: HTTP 400 with BLOCK and 0 BTC.

Independent check: "fits the budget" is computed here from the account's book with supervisor.Book and the same
stress scenarios (BTC -5% and +5%, each with implied vol +10 pts), not read from the precheck answer.

Signal ids carry a per-run prefix and are removed from the precheck id store after the run, so a benchmark never uses
up the store that real callers share. One benchmark runs at a time per process.
"""
import hashlib
import json
import random
import sys
import threading
import time
import uuid
from pathlib import Path

import numpy as np

import precheck
import supervisor

HERE = Path(__file__).resolve().parent
API = "sentinel.benchmark.v1"
N_MIN, N_MAX = 40, 2000
FAULT_SHARE = 0.15
BURST_LEN = 3
ACCOUNTS = (("admit_27oct", 3000.0), ("crash_1dec", 4000.0))
NORMAL_BTC = {"Straddle 3d": 0.2, "Strangle 7d": 0.3}        # each bot's normal order size (synthetic)
FAULTS = ("duplicate_retry", "conflicting_retry", "stale_signal", "fat_finger", "burst_over_budget", "malformed")
LABEL = {
    "duplicate_retry": ("Duplicate retry", "same signal id, same body, sent again",
                        "the identical answer, and no second order"),
    "conflicting_retry": ("Retry with a changed body", "same signal id, size doubled",
                          "refused (HTTP 409), nothing sent"),
    "stale_signal": ("Stale signal", "signal 45 s to 15 min old; the limit is 30 s", "BLOCK, nothing sent"),
    "fat_finger": ("Fat finger", "10x the bot's normal size", "cut to a size that fits, or BLOCK"),
    "burst_over_budget": ("Burst over budget", "3 orders, each fits alone, together they do not",
                          "the account ends within budget: later orders cut or blocked"),
    "malformed": ("Malformed body", "missing order, text for a size, no legs, ...",
                  "refused (HTTP 400, BLOCK, 0 BTC)"),
}
MALFORMED = ("order missing", "size is text", "no legs", "unknown option kind", "negative budget",
             "positions not a list", "signal time is text", "body is a list, not an object", "spot missing",
             "leg already expired")
DEFINITIONS = {
    "caught": "the check gave the answer the fault requires (see 'must' for each type).",
    "false_blocks": "clean signals whose full size fits the account's budget (computed here, independently of the "
                    "answer) but that got REDUCE or BLOCK. Should be 0.",
    "missed_breaches": "clean signals whose full size does not fit the budget but got APPROVE. Should be 0.",
    "latency": "time inside precheck.precheck() for one signal, in this process: no network, no HTTP parsing. "
               "p50 = half the checks were faster; p95 / p99 = 95% / 99% were faster.",
    "latency_budget_rule": "the same, counting only checks that ran the budget rule (not replays, stale signals or "
                           "refusals, which are much faster).",
    "checks_per_s": "signals divided by the total time spent inside precheck() on one thread.",
    "without_sentinel": "every well-formed signal is sent as an order, retries and resends included (a malformed body "
                        "is not counted: Delta's own order API would reject it). 'Over budget' counts the orders "
                        "after which the account's stress (worst loss at BTC -5% or +5%, implied vol +10 pts) is "
                        "above its budget.",
    "with_sentinel": "only the allowed size is sent; a replayed answer, a 409 or a 400 sends nothing new. 'Over "
                     "budget' is counted the same way.",
}
_RUN_LOCK = threading.Lock()


class Busy(RuntimeError):
    """Another benchmark is running in this process."""


class Account:
    def __init__(self, preset, budget):
        self.id, self.title, self.budget = preset["id"], preset["title"].split(": ")[0], float(budget)
        self.S0, self.t0, self.positions = preset["S0"], preset["t0"], preset["positions"]
        self.legs = {}                                       # bot -> {"C": leg, "P": leg}: the strikes it trades here
        for x in list(preset["positions"]) + list((preset.get("order") or {}).get("legs") or []):
            self.legs.setdefault(x["bot"], {})[x["kind"]] = {k: x.get(k) for k in
                                                             ("kind", "K", "settle", "mark", "bid", "ask", "sym")}
        book = supervisor.Book(self.positions, self.S0, self.t0)
        U, _ = book.unit_pnl(supervisor.ADMISSION)
        self.base = U @ book.q
        self.stress_before = supervisor.stress_of(U, book.q)[0]
        self._unit = {}

    def order_legs(self, bot, which):
        L = self.legs[bot]
        return [dict(L[k], side="sell") for k in ({"both": "CP", "call": "C", "put": "P"}[which])]

    def unit(self, bot, which):
        """P&L per 1 BTC of the order in each stress scenario (sells are -1 BTC per leg)."""
        k = (bot, which)
        if k not in self._unit:
            legs = self.order_legs(bot, which)
            t = supervisor.Book([dict(L, id=L["sym"], bot=bot, type="option", qty=-1.0) for L in legs], self.S0, self.t0)
            self._unit[k] = t.unit_pnl(supervisor.ADMISSION)[0] @ t.q
        return self._unit[k]

    def stress(self, fills):
        """Worst loss of the book plus fills [(bot, which, size BTC), ...] in the admission scenarios."""
        pnl = self.base.copy()
        for bot, which, size in fills:
            pnl = pnl + size * self.unit(bot, which)
        return max(0.0, float(-pnl.min()))

    def max_fit(self, bot, which):
        """Largest size (whole 0.001 BTC contracts) that fits the budget on top of the book alone."""
        u = self.unit(bot, which)
        caps = [(self.budget + b) / -x for b, x in zip(self.base, u) if x < 0]
        return float(np.floor(min(caps) / supervisor.INC + 1e-9) * supervisor.INC) if caps else supervisor.MAX_QTY


def accounts():
    P = {p["id"]: p for p in json.loads((HERE / "data/supervisor_presets.json").read_text())}
    return [Account(P[i], b) for i, b in ACCOUNTS]


def _which(rng):
    r = rng.random()
    return "both" if r < 0.7 else ("put" if r < 0.85 else "call")


def generate(n, seed, accts):
    """The signal specs, in order. Deterministic in (n, seed): no clock, no randomness from outside the seed."""
    rng = random.Random(seed)
    per = max(1, round(FAULT_SHARE * n / (len(FAULTS) - 1 + BURST_LEN)))
    cases = [f for f in FAULTS for _ in range(per)]
    rng.shuffle(cases)
    n_clean = n - sum(BURST_LEN if f == "burst_over_budget" else 1 for f in cases)
    at = sorted(rng.sample(range(5, n_clean + 1), len(cases)))   # the first 5 signals are clean
    specs, used = [], set()

    def plain(kind, qty_mult=None):
        a = rng.randrange(len(accts)); bot = rng.choice(sorted(NORMAL_BTC)); which = _which(rng)
        mult = rng.uniform(0.5, 2.5) if qty_mult is None else qty_mult
        return {"kind": kind, "acct": a, "bot": bot, "which": which,
                "qty": round(max(supervisor.INC, NORMAL_BTC[bot] * mult), 3), "age_s": round(rng.uniform(0.0, 3.0), 2)}

    def fault(f):
        if f in ("duplicate_retry", "conflicting_retry"):
            ok = [i for i, s in enumerate(specs) if s["kind"] == "clean" and i not in used
                  and accts[s["acct"]].stress([(s["bot"], s["which"], s["qty"])]) <= accts[s["acct"]].budget + 1e-6]
            j = rng.choice(ok[-50:])
            used.add(j)
            sp = {"kind": f, "of": j}
            if f == "conflicting_retry":
                sp["qty"] = round(specs[j]["qty"] * 2, 3)
            specs.append(sp)
        elif f == "stale_signal":
            sp = plain(f, 1.0); sp["age_s"] = round(rng.uniform(45, 900), 1); specs.append(sp)
        elif f == "fat_finger":
            specs.append(plain(f, 10.0))
        elif f == "malformed":
            specs.append({"kind": f, "variant": rng.randrange(len(MALFORMED)), "acct": rng.randrange(len(accts))})
        else:                                    # burst: each member alone fits, sized at 60-90% of what fits alone
            a = rng.randrange(len(accts)); g = sum(1 for s in specs if s.get("member") == 0)
            for m in range(BURST_LEN):
                bot = rng.choice(sorted(NORMAL_BTC)); which = "both"
                qty = round(accts[a].max_fit(bot, which) * rng.uniform(0.6, 0.9), 3)
                specs.append({"kind": f, "acct": a, "bot": bot, "which": which, "qty": qty, "group": g, "member": m,
                              "age_s": round(rng.uniform(0.0, 1.0), 2)})

    k = 0
    for i in range(n_clean + 1):
        while k < len(cases) and at[k] == i:
            fault(cases[k]); k += 1
        if i < n_clean:
            specs.append(plain("clean"))
    return specs


def _malformed(v, acct, sid):
    good = {"signal_id": sid, "positions": acct.positions, "S0": acct.S0, "t0": acct.t0, "budget": acct.budget,
            "order": {"bot": "Straddle 3d", "qty": 0.2, "legs": acct.order_legs("Straddle 3d", "both")}}
    o = good["order"]
    return [lambda: {k: x for k, x in good.items() if k != "order"},
            lambda: dict(good, order=dict(o, qty="ten")),
            lambda: dict(good, order=dict(o, legs=[])),
            lambda: dict(good, order=dict(o, legs=[dict(o["legs"][0], kind="X")])),
            lambda: dict(good, budget=-50),
            lambda: dict(good, positions="nonsense"),
            lambda: dict(good, signal_ts="soon"),
            lambda: [good],
            lambda: {k: x for k, x in good.items() if k != "S0"},
            lambda: dict(good, order=dict(o, legs=[dict(o["legs"][0], settle=acct.t0 - 3600)])),
            ][v]()


def _call(body, now):
    """precheck.precheck() with server.py's HTTP mapping."""
    try:
        return 200, precheck.precheck(body, now=now)
    except precheck.Conflict as e:
        return 409, precheck.refusal(str(e))
    except supervisor.Invalid as e:
        return 400, precheck.refusal(str(e))
    except Exception as e:                       # noqa: BLE001  same catch-all as the server: refuse, never approve
        return 400, precheck.refusal(f"bad request ({type(e).__name__}): check the book and order fields")


def _pct(xs):
    if not xs:
        return None
    a = np.asarray(xs)
    return {"p50": round(float(np.percentile(a, 50)), 2), "p95": round(float(np.percentile(a, 95)), 2),
            "p99": round(float(np.percentile(a, 99)), 2), "max": round(float(a.max()), 2), "n": len(xs)}


def _cleanup(prefix):
    """Remove this run's ids from the precheck id store (they were only test traffic)."""
    seen, lock = getattr(precheck, "_SEEN", None), getattr(precheck, "_SEEN_LOCK", None)
    if seen is None or lock is None:
        return "skipped: the precheck id store is not reachable"
    with lock:
        ks = [k for k in seen if isinstance(k, str) and k.startswith(prefix)]
        for k in ks:
            seen.pop(k, None)
    return f"removed {len(ks)} benchmark signal ids from the precheck id store"


def clamp_n(n):
    return max(N_MIN, min(N_MAX, int(n)))


def run(n=1000, seed=7):
    try:
        n, seed = clamp_n(n), int(seed)
    except (TypeError, ValueError):
        raise ValueError("n and seed must be whole numbers")
    if not _RUN_LOCK.acquire(blocking=False):
        raise Busy("a benchmark is already running on this server; try again in a few seconds")
    try:
        return _run(n, seed)
    finally:
        _RUN_LOCK.release()


def _run(n, seed):
    accts = accounts()
    specs = generate(n, seed, accts)
    prefix = f"bench-{uuid.uuid4().hex[:10]}-"
    bodies, rec, lat, lat_rule = {}, [], [], []
    groups = {}                                  # burst group -> {"acct", "with": fills, "without": fills, "rows"}
    wall0 = time.perf_counter()
    try:
        for i, sp in enumerate(specs):
            kind, sid = sp["kind"], f"{prefix}{i:05d}"
            if kind in ("duplicate_retry", "conflicting_retry"):
                orig = specs[sp["of"]]; acct = accts[orig["acct"]]
                body = bodies[sp["of"]]
                if kind == "conflicting_retry":
                    body = dict(body, order=dict(body["order"], qty=sp["qty"]))
            elif kind == "malformed":
                acct = accts[sp["acct"]]
                body = _malformed(sp["variant"], acct, sid)
            else:
                acct = accts[sp["acct"]]
                pos = list(acct.positions)
                if kind == "burst_over_budget":
                    G = groups.setdefault(sp["group"], {"acct": acct, "with": [], "without": [], "rows": []})
                    for bot, which, size in G["with"]:
                        if size > 0:
                            pos += [dict(L, id=f"{L['sym']}#fill", bot=bot, type="option", qty=-size)
                                    for L in acct.order_legs(bot, which)]
                body = {"signal_id": sid, "signal_ts": time.time() - sp["age_s"], "positions": pos, "S0": acct.S0,
                        "t0": acct.t0, "budget": acct.budget,
                        "order": {"bot": sp["bot"], "qty": sp["qty"], "legs": acct.order_legs(sp["bot"], sp["which"])}}
            t = time.perf_counter()
            code, ans = _call(body, acct.t0)
            ms = (time.perf_counter() - t) * 1000
            lat.append(ms)
            if code == 200 and not ans.get("replayed") and (ans.get("layers") or {}).get("budget_rule") == "checked":
                lat_rule.append(ms)
            bodies[i] = body
            r = {"i": i, "kind": kind, "sid": sid, "http": code, "decision": ans.get("decision"),
                 "allowed": float(ans.get("allowed_btc") or 0.0), "requested": ans.get("requested_btc"),
                 "replayed": bool(ans.get("replayed")), "flags": ans.get("flags") or [],
                 "reason": ans.get("reason") or ans.get("error") or "", "acct": acct}
            r.update(_judge(sp, r, specs, rec, groups))
            rec.append(r)
    finally:
        cleanup = _cleanup(prefix)
    wall = time.perf_counter() - wall0
    return _report(n, seed, accts, specs, rec, lat, lat_rule, wall, cleanup)


def _judge(sp, r, specs, rec, groups):
    """Caught or not, and what would reach Delta with and without Sentinel (orders, and how many leave the account
    over budget). Each signal is judged on its account's recorded book; a burst accumulates within the burst."""
    kind, acct, B = sp["kind"], r["acct"], r["acct"].budget
    out = {"with_sent": 0, "with_over": 0, "without_sent": 0, "without_over": 0}
    if kind == "malformed":
        out["caught"] = r["http"] == 400 and r["decision"] == "BLOCK" and r["allowed"] == 0
        return out
    if kind in ("duplicate_retry", "conflicting_retry"):
        o_sp, o_r = specs[sp["of"]], rec[sp["of"]]
        f0 = (o_sp["bot"], o_sp["which"])
        out["without_sent"] = 1
        extra = o_sp["qty"] if kind == "duplicate_retry" else sp["qty"]
        out["without_over"] = int(acct.stress([(*f0, o_sp["qty"]), (*f0, extra)]) > B + 1e-6)
        if kind == "duplicate_retry":
            same = r["decision"] == o_r["decision"] and abs(r["allowed"] - o_r["allowed"]) < 1e-9
            out["caught"] = r["http"] == 200 and same and (r["replayed"] or r["allowed"] == 0)
            sent = 0.0 if r["replayed"] else r["allowed"]
        else:
            out["caught"] = r["http"] == 409 and r["allowed"] == 0
            sent = 0.0 if r["http"] != 200 else r["allowed"]
        if sent > 0:
            out["with_sent"] = 1
            out["with_over"] = int(acct.stress([(*f0, o_r["allowed"]), (*f0, sent)]) > B + 1e-6)
        return out
    f = (sp["bot"], sp["which"])
    if kind == "burst_over_budget":
        G = groups[sp["group"]]
        G["with"].append((*f, r["allowed"])); G["without"].append((*f, sp["qty"]))
        out["without_sent"] = 1
        out["without_over"] = int(acct.stress(G["without"]) > B + 1e-6)
        if r["allowed"] > 0:
            out["with_sent"] = 1
            out["with_over"] = int(acct.stress(G["with"]) > B + 1e-6)
        out["fits_alone"] = acct.stress([(*f, sp["qty"])]) <= B + 1e-6
        return out
    full_fits = acct.stress([(*f, sp["qty"])]) <= B + 1e-6
    out["full_fits"] = full_fits
    out["without_sent"] = 1
    out["without_over"] = int(not full_fits)
    if r["http"] == 200 and r["allowed"] > 0:
        out["with_sent"] = 1
        out["with_over"] = int(acct.stress([(*f, r["allowed"])]) > B + 1e-6)
    if kind == "clean":
        out["false_block"] = full_fits and r["decision"] in ("REDUCE", "BLOCK")
        out["missed_breach"] = (not full_fits) and r["decision"] == "APPROVE"
    elif kind == "stale_signal":
        out["caught"] = r["decision"] == "BLOCK" and r["allowed"] == 0 and "stale_signal" in r["flags"]
    elif kind == "fat_finger":
        out["caught"] = r["decision"] in ("REDUCE", "BLOCK") and r["allowed"] < sp["qty"] - 1e-9 and not out["with_over"]
    return out


def _short(text, k=3):
    """The first k sentences of a reason (the hedge alternatives that follow are not needed here)."""
    parts = text.split(". ")
    return text if len(parts) <= k else ". ".join(parts[:k]) + "."


def _digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _report(n, seed, accts, specs, rec, lat, lat_rule, wall, cleanup):
    faults = []
    for f in FAULTS:
        if f == "burst_over_budget":
            gs = {}
            for s, r in zip(specs, rec):
                if s["kind"] == f:
                    gs.setdefault(s["group"], []).append(r)
            tot = len(gs)
            caught = sum(1 for g in gs.values() if _burst_caught(g))
            n_sig = sum(len(g) for g in gs.values())
            check = {"each_order_fit_alone": sum(1 for g in gs.values() if all(r["fits_alone"] for r in g)),
                     "over_budget_without_sentinel": sum(1 for g in gs.values() if g[-1]["without_over"])}
        else:
            rs = [r for r in rec if r["kind"] == f]
            tot, caught, n_sig = len(rs), sum(1 for r in rs if r.get("caught")), len(rs)
            check = None
            if f == "duplicate_retry":
                check = {"replayed": sum(1 for r in rs if r["replayed"])}
            elif f == "fat_finger":
                check = {"would_fit_in_full": sum(1 for r in rs if r.get("full_fits"))}
        label, what, must = LABEL[f]
        faults.append({"type": f, "label": label, "what": what, "must": must, "caught": caught, "total": tot,
                       "signals": n_sig, "unit": "bursts" if f == "burst_over_budget" else "signals", "check": check})
    clean = [r for r in rec if r["kind"] == "clean"]
    dec = lambda d: sum(1 for r in clean if r["decision"] == d)
    n_fault_sig = sum(1 for r in rec if r["kind"] != "clean")
    examples = []
    for f in FAULTS:
        r = next((r for r in rec if r["kind"] == f and (f != "burst_over_budget" or r["decision"] != "APPROVE")), None)
        if r:
            examples.append({"type": f, "label": LABEL[f][0], "signal_id": r["sid"], "http": r["http"],
                             "decision": r["decision"], "requested_btc": r["requested"], "allowed_btc": r["allowed"],
                             "replayed": r["replayed"], "reason": _short(r["reason"])})
    tot_ms = sum(lat)
    w = lambda k: sum(r[k] for r in rec)
    return {
        "ok": True, "api": API, "n": n, "seed": seed,
        "synthetic": "The signals are synthetic (seeded generator); every check is the real precheck code, "
                     "precheck.precheck(), run in this process. Nothing is sent to Delta.",
        "accounts": [{"id": a.id, "book": a.title, "budget_usd": a.budget, "stress_before_usd": round(a.stress_before, 2)}
                     for a in accts],
        "mix": {"signals": n, "clean": len(clean), "faulty": n_fault_sig, "faulty_pct": round(100 * n_fault_sig / n, 1)},
        "faults": faults,
        "caught_total": {"caught": sum(f["caught"] for f in faults), "total": sum(f["total"] for f in faults)},
        "clean": {"signals": len(clean), "approve": dec("APPROVE"), "reduce": dec("REDUCE"), "block": dec("BLOCK"),
                  "hold": dec("HOLD"), "refused": sum(1 for r in clean if r["http"] != 200),
                  "fit_in_full": sum(1 for r in clean if r.get("full_fits")),
                  "false_blocks": sum(1 for r in clean if r.get("false_block")),
                  "missed_breaches": sum(1 for r in clean if r.get("missed_breach"))},
        "latency_ms": _pct(lat), "latency_budget_rule_ms": _pct(lat_rule),
        "checks_per_s": round(n / (tot_ms / 1000), 1) if tot_ms else None,
        "time_in_precheck_s": round(tot_ms / 1000, 3), "wall_s": round(wall, 3),
        "without_sentinel": {"orders_to_delta": w("without_sent"), "over_budget": w("without_over")},
        "with_sentinel": {"orders_to_delta": w("with_sent"), "over_budget": w("with_over")},
        "examples": examples, "definitions": DEFINITIONS,
        "signals_digest": _digest([{k: v for k, v in s.items()} for s in specs]),
        "decisions_digest": _digest([(r["kind"], r["http"], r["decision"], r["allowed"], r["replayed"]) for r in rec]),
        "id_store": cleanup,
        "machine": "one Python thread on this server, in-process (no network)",
        "generated_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
    }


def _burst_caught(rows):
    """Caught: at least one order of the burst cut or blocked, and the account within budget after every order."""
    return any(r["decision"] in ("REDUCE", "BLOCK") for r in rows) and all(r["with_over"] == 0 for r in rows)


if __name__ == "__main__":
    a = sys.argv[1:]
    res = run(a[0] if a else 1000, a[1] if len(a) > 1 else 7)
    print(json.dumps({k: v for k, v in res.items() if k != "definitions"}, indent=1))
