"""Forward paper test of Sentinel v3 (policy frozen at commit 6c6995b). Pre-registered in FORWARD_PREREG.md.

Paper only: reads public Delta quotes recorded by record_quotes.py and public hourly BTC mark candles. Sends nothing.
Every decision and fill is appended to data/forward/ledger.jsonl before anything is evaluated.
    .venv/bin/python forward.py run       # loop: decide at the 12:00 UTC bar, fill at 13:00, mark and stop hourly
    .venv/bin/python forward.py status    # print the book and P&L now

Operational amendment, 16 Dec 2026 ~01:40 IST, before the first decision (FORWARD_PREREG.md, "Amendment 1"); no policy
or parameter changed: (1) a bar's settlements, fills and marks run before that bar's decision, as in study.simulate,
so a bot whose option expires at 12:00 can re-enter at 12:00; (2) a network error is logged and retried instead of
ending the run; (3) a candle page fetched before its bar was published is fetched again; (4) a decision bar with no
quotes (Mac asleep, recorder down) is logged once as missed; (5) the execution cost is logged for every listed entry.

Amendment 2, 16 Dec 2026 ~02:00 IST, before the first decision: two comparison books are added and frozen now, so the
forward window can answer "does Sentinel beat a fixed size?" on unseen data. "fixed_022": every entry at 0.22 BTC with
the study's plain 10% stop, no health lock, no gate (study policy D). "unmanaged": the original bots at 1 BTC, no
controls (study policy A). The v3 ("bots") and v2 ("v2_shadow") books and their code paths are unchanged.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

import exec_cost as ec
import study
from health import MarketHealth
import marketdata
from marketdata import candles
from replay2 import BOTS, BUDGET, SCEN, SLEEVE
from tqe import Engine

HERE = Path(__file__).parent
OUT = HERE / "data" / "forward"
LEDGER, STATE = OUT / "ledger.jsonl", OUT / "state.json"
HOUR, DAY = 3600, 86400
T0 = study.ts("2026-12-16") + 12 * HOUR          # first decision: 16 Dec 2026 12:00 UTC
END = study.ts("2026-12-31") + 12 * HOUR
COST, STOP = 0.015, 0.10
SLACK = 20 * 60                                    # a snapshot must fall within 20 min after the bar
ALL3 = ("vol_ratio", "shock", "changepoint")
FIXED_BOOKS = {"fixed_022": {"size": 0.22, "stop": "plain"}, "unmanaged": {"size": 1.0, "stop": None}}   # amendment 2
BOOKS = ("bots", "v2_shadow") + tuple(FIXED_BOOKS)


def log(rec):
    OUT.mkdir(parents=True, exist_ok=True)
    rec = {"logged_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **rec}
    with LEDGER.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec)[:400], flush=True)


def new_book():
    return {b["name"]: {"cash": SLEEVE, "legs": [], "peak": SLEEVE, "stopped": False, "pending": None,
                        "pend_exit": None} for b in BOTS}


def load_state():
    s = json.loads(STATE.read_text()) if STATE.exists() else {"decided": [], "locked": False}
    for bn in BOOKS:
        s.setdefault(bn, new_book())
    return s


def save_state(s):
    OUT.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, indent=1))


def snapshot_at(t, slack=20 * 60):
    """First recorded quote snapshot at or after t (within slack), else None."""
    f = ec.QUOTES / (time.strftime("%Y-%m-%d", time.gmtime(t)) + ".jsonl")
    if not f.exists():
        return None
    for line in f.open():
        raw = json.loads(line)
        if t <= raw["t"] <= t + slack:
            return ec.parse_snapshot(raw)
    return None


def latest_snapshot():
    files = sorted(ec.QUOTES.glob("*.jsonl"))
    if not files:
        return None
    last = None
    for line in files[-1].open():
        last = line
    return ec.parse_snapshot(json.loads(last)) if last else None


def market(t):
    start = study.ts("2026-04-01")
    und = candles("MARK:BTCUSD", start, t)
    if t not in und:      # fetched before the bar was published: forget the cached last page so the next try refetches
        s = start + ((t - start - 1) // (2000 * HOUR)) * 2000 * HOUR
        marketdata.forget("/history/candles", {"resolution": "1h", "symbol": "MARK:BTCUSD", "start": s, "end": t})
    return {k: v for k, v in und.items() if k <= t}


def health_state(und, t):
    """Same construction as study.simulate: fit on days -90..-30 and calibrate on days -30..0 before T0."""
    all_t = sorted(und); idx = {x: i for i, x in enumerate(all_t)}
    closes = np.array([und[x] for x in all_t]); i0 = idx[T0] if T0 in idx else idx[max(x for x in all_t if x <= T0)]
    mh = MarketHealth(closes, slice(i0 - 90 * 24, i0 - 30 * 24), slice(i0 - 30 * 24, i0))
    locked, watch, last = False, 0, None
    for x in all_t[i0: idx[t] + 1]:
        last = mh.at(idx[x])
        watch = watch + 1 if last["health"] < 70 else 0
        locked = locked or last["health"] < 40
    return {"health": last["health"], "driver": last["top"], "watch": watch, "locked": locked}


def legs_of(book):
    return [L for b in book.values() for L in b["legs"]]


def decide(t, s, now=None):
    """True when decided, False to retry later, "missed" when no quotes exist for this decision bar."""
    snap = snapshot_at(t, SLACK)
    if snap is None:
        if (now or time.time()) - t <= SLACK + 60:
            return False                                   # the recorder may still write a snapshot for this bar
        log({"t": t, "event": "missed_decision",
             "note": "no recorded quotes within 20 min of the decision bar (Mac asleep or recorder down)"})
        s.setdefault("missed", []).append(t)
        return "missed"
    und = market(t)
    if t not in und:
        return False                                       # bar not published yet; retry
    S = und[t]; h = health_state(und, t); eng = Engine(und)
    for book_name, use_tqe in (("bots", True), ("v2_shadow", False)):
        book = s[book_name]
        asks = []
        for spec in BOTS:
            b = book[spec["name"]]
            if b["legs"] or b["pending"] or b["stopped"]:
                continue
            o = ec.choose(snap, spec)
            rec = {"t": t, "event": "decision", "book": book_name, "bot": spec["name"], "spot_mark": S,
                   "health": h["health"], "locked": h["locked"], "watch": h["watch"]}
            if o is None:
                log(dict(rec, action="no_listing")); continue
            q = {k: snap["quotes"][o[k][1]] for k in "CP"}
            if not all(q[k]["mark"] for k in "CP"):            # as study.simulate: no mark, no listing
                log(dict(rec, action="no_listing", call=o["C"][1], put=o["P"][1])); continue
            legs = tuple((k, o[k][0], q[k]["mark"]) for k in "CP")
            rec.update(call=o["C"][1], put=o["P"][1], settle=o["settle"], marks={k: q[k]["mark"] for k in "CP"},
                       bids={k: q[k]["best_bid"] for k in "CP"}, asks={k: q[k]["best_ask"] for k in "CP"},
                       snapshot_t=snap["t"], exec_cost=ec.assess(snap, ec.bot_legs(o)))
            if h["locked"] or h["watch"] >= 2:
                log(dict(rec, action="enter", size=0.0, why="risk locked" if h["locked"] else "health below 70"))
                continue
            if use_tqe:
                a = eng.assess(t, S, legs, o["settle"])
                rec["tqe"] = a
                rec["exec_cost"] = ec.assess(snap, ec.bot_legs(o), edge_usd=a.get("expected_pnl"))
                if a["decision"] == "SKIP":
                    log(dict(rec, action="enter", size=0.0, why=a["reason"])); continue
            asks.append((spec["name"], o, legs, rec))
        if not asks:
            continue
        base = study.scen_pnl(legs_of(book), S, t) if legs_of(book) else [0.0] * len(SCEN)
        unit = [0.0] * len(SCEN)
        for _, o, legs, _ in asks:
            u = study.scen_pnl([{"kind": k, "K": K, "settle": o["settle"], "qty": -1.0, "last": m} for k, K, m in legs], S, t)
            unit = [x + y for x, y in zip(unit, u)]
        size = 0.0
        for sz in [x / 10 for x in range(10, 0, -1)]:
            if -min(x + sz * u for x, u in zip(base, unit)) <= BUDGET:
                size = sz; break
        stress = {"budget": BUDGET, "book_now": round(-min(base), 2) + 0.0, "with_all_at_1btc": round(-min(x + u for x, u in zip(base, unit)), 2),
                  "at_allowed_size": round(-min(x + size * u for x, u in zip(base, unit)), 2) if size else None,
                  "n_requests": len(asks)}
        for name, o, legs, rec in asks:
            log(dict(rec, action="enter", size=size, stress=stress, why=None if size == 1.0 else "joint stress over budget, shared pro rata"))
            if size > 0:
                book[name]["pending"] = {"fill_at": t + HOUR, "settle": o["settle"], "size": size,
                                         "legs": [{"sym": o[k][1], "kind": k, "K": o[k][0]} for k in "CP"]}
    for book_name, cfg in FIXED_BOOKS.items():          # amendment 2: fixed size, no health lock, no gate, no forecast
        book = s[book_name]
        for spec in BOTS:
            b = book[spec["name"]]
            if b["legs"] or b["pending"] or b["stopped"]:
                continue
            o = ec.choose(snap, spec)
            rec = {"t": t, "event": "decision", "book": book_name, "bot": spec["name"], "spot_mark": S}
            if o is None:
                log(dict(rec, action="no_listing")); continue
            q = {k: snap["quotes"][o[k][1]] for k in "CP"}
            if not all(q[k]["mark"] for k in "CP"):
                log(dict(rec, action="no_listing", call=o["C"][1], put=o["P"][1])); continue
            log(dict(rec, action="enter", size=cfg["size"], call=o["C"][1], put=o["P"][1], settle=o["settle"],
                     marks={k: q[k]["mark"] for k in "CP"}, snapshot_t=snap["t"], why="fixed size, no controls"))
            b["pending"] = {"fill_at": t + HOUR, "settle": o["settle"], "size": cfg["size"],
                            "legs": [{"sym": o[k][1], "kind": k, "K": o[k][0]} for k in "CP"]}
    s["decided"].append(t)
    return True


def mark_hour(t, s):
    """Fill pending entries, settle, mark, stop. Primary convention = study (mark, 1.5% cost, fill next bar).
    Executable convention (best bid / best ask + Delta fee) is tracked alongside for every fill."""
    snap = snapshot_at(t)
    if snap is None:
        log({"t": t, "event": "no_snapshot", "note": "no recorded quotes within 20 min of the bar: marks, fills and stops wait"})
        return
    und = market(t); S = und.get(t)
    for book_name in BOOKS:
        book = s[book_name]
        stop_rule = FIXED_BOOKS[book_name]["stop"] if book_name in FIXED_BOOKS else "scaled"
        for name, b in book.items():
            p = b["pending"]
            if p and t >= p["fill_at"]:
                qs = [snap["quotes"].get(L["sym"]) for L in p["legs"]]
                if all(q and q["mark"] for q in qs):
                    for L, q in zip(p["legs"], qs):
                        b["legs"].append(dict(L, settle=p["settle"], qty=-p["size"], last=q["mark"]))
                        b["cash"] += p["size"] * q["mark"] * (1 - COST)
                    ex = ec.assess(snap, [{"symbol": L["sym"], "qty_btc": p["size"]} for L in p["legs"]])
                    log({"t": t, "event": "fill", "book": book_name, "bot": name, "size": p["size"],
                         "marks": [q["mark"] for q in qs], "bids": [q["best_bid"] for q in qs],
                         "executable_cost_usd": ex["total_cost_usd"], "assumed_cost_usd": ex["assumed_cost_usd"]})
                    b["pending"] = None
            for L in list(b["legs"]):
                if t >= L["settle"]:
                    Ss = und.get(L["settle"], S)
                    if Ss is None:
                        continue                               # settlement mark not published yet: next hour
                    b["cash"] += L["qty"] * (max(0, Ss - L["K"]) if L["kind"] == "C" else max(0, L["K"] - Ss))
                    b["legs"].remove(L)
                    log({"t": t, "event": "settle", "book": book_name, "bot": name, "sym": L["sym"], "spot": Ss})
            for L in b["legs"]:
                q = snap["quotes"].get(L["sym"])
                if q and q["mark"]:
                    L["last"] = q["mark"]
            if b["pend_exit"] and t >= b["pend_exit"]:
                ex = ec.assess(snap, [{"symbol": L["sym"], "side": "buy", "qty_btc": -L["qty"]} for L in b["legs"]])
                for L in b["legs"]:
                    b["cash"] += L["qty"] * L["last"] * (1 + COST)
                log({"t": t, "event": "stop_exit", "book": book_name, "bot": name,
                     "executable_cost_usd": ex["total_cost_usd"]})
                b["legs"] = []; b["pend_exit"] = None
            eq = b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"])
            b["peak"] = max(b["peak"], eq)
            if b["legs"] and not b["stopped"] and stop_rule:
                size = max(abs(L["qty"]) for L in b["legs"])
                floor = b["peak"] - STOP * b["peak"] * size if stop_rule == "scaled" else (1 - STOP) * b["peak"]
                if eq < floor:
                    b["stopped"] = True; b["pend_exit"] = t + HOUR
                    log({"t": t, "event": "stop", "book": book_name, "bot": name, "equity": round(eq, 2)})
    log({"t": t, "event": "mark", **{bn: round(sum(b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"])
                                                   for b in s[bn].values()) - 2 * SLEEVE, 2)
                                     for bn in BOOKS}})


def step(s, now):
    """One pass: first mark the current bar (settle, fill, stop), then any decision that is due."""
    bar = now - now % HOUR
    if T0 < bar <= END and bar not in s["marked"] and now - bar >= 6 * 60:
        mark_hour(bar, s); s["marked"].append(bar); save_state(s)
    d = T0
    while d <= min(bar, END):
        due = d not in s["decided"] and d not in s.get("missed", []) and now - d >= 6 * 60
        waiting_for_marks = d > T0 and d not in s["marked"] and now - d <= SLACK + 60
        if due and not waiting_for_marks:
            r = decide(d, s, now)
            if r:
                save_state(s)
        d += DAY


def run():
    s = load_state()
    s.setdefault("marked", []); s.setdefault("missed", [])
    errors = set()
    while True:
        now = int(time.time())
        try:
            step(s, now)
        except Exception as e:                             # a network blip must not end a 15-day test
            key = (now - now % HOUR, type(e).__name__)
            print("error", repr(e)[:300], flush=True)
            if key not in errors:
                errors.add(key)
                log({"t": now, "event": "error", "error": repr(e)[:300], "note": "retried every minute"})
            s = load_state(); s.setdefault("marked", []); s.setdefault("missed", [])
        time.sleep(60)


def status():
    s = load_state()
    for bn in BOOKS:
        tot = sum(b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"]) for b in s[bn].values()) - 2 * SLEEVE
        print(bn, f"P&L ${tot:,.2f}", {n: (len(b["legs"]), b["stopped"]) for n, b in s[bn].items()})


if __name__ == "__main__":
    {"run": run, "status": status}[sys.argv[1] if len(sys.argv) > 1 else "status"]()
