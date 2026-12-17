"""Delta Sentinel demo server (stdlib only; works offline from frozen data).

    .venv/bin/python server.py            # http://localhost:8800
"""
import calendar
import json
import os
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

import exec_cost
import gate

HERE = Path(__file__).parent
WEB = HERE / "web"
STATE = Path(os.environ.get("SENTINEL_STATE_DIR") or HERE / "data")    # writable: /tmp on a read-only host
STATE.mkdir(parents=True, exist_ok=True)
LOCK = threading.Lock()
CON = gate.connect(Path(os.environ["SENTINEL_DB"])) if os.environ.get("SENTINEL_DB") else gate.connect()
gate.reset(CON)
FEED = {"stale": False}                                 # presenter's "make feed stale" switch
# Hosts this server answers POSTs for: local, plus the hosted domain(s). A fixed list, never the request's own Host
# header, so a DNS-rebinding page (its own hostname pointed at 127.0.0.1) and cross-site forms are both refused.
ALLOWED_HOSTS = {"localhost", "127.0.0.1"} | {h.strip().lower() for h in (os.environ.get("SENTINEL_PUBLIC_HOSTS") or "").split(",") if h.strip()} \
    | {(os.environ.get(k) or "").split(":")[0].lower() for k in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_BRANCH_URL") if os.environ.get(k)}
WRITE_TOKEN = os.environ.get("SENTINEL_WRITE_TOKEN") or None     # hosted copy: testnet writes need this passcode
PRECHECK_KEY = os.environ.get("SENTINEL_PRECHECK_KEY") or None  # set it and POST /api/v1/precheck needs header X-Sentinel-Key (fails closed)


def tick():
    """Keep the demo feed fresh on every request too (a host may freeze the heartbeat thread between requests)."""
    if not FEED["stale"]:
        CON.execute("UPDATE state SET feed_ts=? WHERE account='demo'", (time.time(),))
EXEC_LOCK, EXEC_CACHE = threading.Lock(), {"key": None, "val": None}


def exec_cost_view():
    """Measured execution cost from the local quote files (recomputed only when they grow); else the saved summary."""
    with EXEC_LOCK:
        files = sorted(exec_cost.QUOTES.glob("*.jsonl")) if exec_cost.QUOTES.exists() else []
        key = tuple((f.name, f.stat().st_size) for f in files)
        if key and key == EXEC_CACHE["key"]:
            return EXEC_CACHE["val"]
        err = None
        if files:
            try:
                val = exec_cost.summarise(exec_cost.load_snapshots(exec_cost.QUOTES))
                if val["n_snapshots"]:
                    val.update(ok=True, source="computed from recorded quotes (data/quotes)")
                    EXEC_CACHE.update(key=key, val=val)
                    return val
            except Exception as e:                      # a malformed file must not take the dashboard down
                err = f"{type(e).__name__}: {e}"
        f = exec_cost.OUT
        if f.exists():
            try:
                val = json.loads(f.read_text())
                val.update(ok=bool(val.get("n_snapshots")), source="saved summary (data/exec_cost_summary.json)")
                return val
            except (ValueError, OSError) as e:
                err = err or f"{type(e).__name__}: {e}"
        return {"ok": False, "error": err or "no quotes recorded yet (run record_quotes.py)"}


def study_v2_view():
    f = HERE / "data" / "study_v2.json"
    if not f.exists():
        return {"error": "not generated (run study_v2.py)"}
    try:
        d = json.loads(f.read_text())
    except ValueError as e:                             # being rewritten by study_v2.py right now
        return {"error": f"unreadable: {e}"}
    keep = ("generated_utc", "frozen_identical", "crash", "twelve_weeks_post_hoc", "v2_minus_c_per_week_pp",
            "order_sensitivity_pp", "fresh_window")
    return {k: d.get(k) for k in keep}


def _read(name):
    f = HERE / "data" / name
    try:
        return json.loads(f.read_text()) if f.exists() else None
    except ValueError:                                  # being rewritten right now
        return None


def study_v3_view():
    """v3 evidence: frozen-run summary, placebo and cost controls, the full comparison table. All retrospective."""
    d, c, t = _read("study_v3.json"), _read("study_v3_controls.json"), _read("study_v3_table.json")
    if not d:
        return {"error": "not generated (run study_v3.py)"}
    keep = ("generated_utc", "twelve_weeks_retrospective", "E_vs_C_v2", "E_vs_D", "E_vs_B", "tqe_decisions",
            "forecast_check", "mutation_test_E", "frozen_v1_identical")
    out = {k: d.get(k) for k in keep}
    out["crash"] = {n: {k: v[k] for k in ("pnl", "mdd", "worst24h")} for n, v in d["crash"].items()}
    fr = d["fresh"]
    out["fresh"] = {"window": fr["window"], "tqe_log": fr["tqe_log"],
                    **{n: {k: fr[n][k] for k in ("pnl", "mdd")} for n in d["policies"]}}
    out["weeks"] = [{"window": w["window"], "t0": w["t0"], **{n: round(w[n]["pnl"] * 100, 2) for n in d["policies"]}}
                    for w in d["windows"][1:-1]]
    out["controls"] = c
    if t:
        out["table"] = {k: t.get(k) for k in ("generated_utc", "matches_study_v3", "vol_target_reference", "policies",
                                               "v3_tradeoff", "v3_decisions", "E_vs_cash", "paired_vs_E")}
    r = _read("study_v3_report.json")
    if r:
        out["derived"] = r
    nl = _read("nutrition.json")
    if nl:
        out["nutrition"] = nl
    return out


FWD_LOCK, PAPER = threading.Lock(), {}


def forward_view():
    """The pre-registered forward test's append-only ledger, as decision receipts. Local files only."""
    import forward
    rows = []
    if forward.LEDGER.exists():
        for line in forward.LEDGER.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    files = sorted(exec_cost.QUOTES.glob("*.jsonl")) if exec_cost.QUOTES.exists() else []
    last_quote = None
    if files:
        with files[-1].open("rb") as fh:                # each line starts {"t": <unix>, ...}; lines are ~100 KB
            fh.seek(0, 2); n = fh.tell(); fh.seek(max(0, n - 1_000_000))
            tail = fh.read()
        k = tail.rfind(b'{"t": ', 0, max(0, len(tail) - 2))
        if k >= 0:
            try:
                last_quote = int(tail[k + 6:k + 30].split(b",", 1)[0])
            except ValueError:
                pass
    return {"t0": forward.T0, "end": forward.END, "now": time.time(), "last_quote_t": last_quote,
            "decisions": [r for r in rows if r.get("event") == "decision"],
            "events": [r for r in rows if r.get("event") in ("fill", "stop", "stop_exit", "settle", "missed_decision", "error")],
            "marks": [{"t": r["t"], "v3": r.get("bots"), "v2": r.get("v2_shadow"), "fixed": r.get("fixed_022"),
                       "unmanaged": r.get("unmanaged")} for r in rows if r.get("event") == "mark"]}


LOCK_HOURS = 24   # the pre-registered test measured the 24 h after a fire, so the live lock covers those 24 h


def live_health(und, t):
    """Market health for the live check: the same detector and calibration as the forward test (forward.health_state),
    but the lock lifts by itself 24 h after the last hour below 40. The forward test keeps its own latched lock, unchanged."""
    import forward
    all_t = sorted(und); idx = {x: i for i, x in enumerate(all_t)}
    closes = np.array([und[x] for x in all_t])
    i0 = idx[forward.T0] if forward.T0 in idx else idx[max(x for x in all_t if x <= forward.T0)]
    mh = forward.MarketHealth(closes, slice(i0 - 90 * 24, i0 - 30 * 24), slice(i0 - 30 * 24, i0))
    watch, last, hist = 0, None, []
    for x in all_t[i0: idx[t] + 1]:
        last = mh.at(idx[x])
        hist.append((x, float(last["health"])))
        watch = watch + 1 if last["health"] < 70 else 0
    below = [x for x, v in hist if x > t - LOCK_HOURS * 3600 and v < 40]
    out = {"health": last["health"], "driver": last["top"], "watch": watch, "locked": bool(below),
           "lock_rule": f"locks below 40; lifts by itself {LOCK_HOURS} h after the last hour below 40"}
    if below:
        out.update(locked_since=below[0], unlocks_at=below[-1] + LOCK_HOURS * 3600,
                   low=round(min(v for x, v in hist if x >= below[0]), 1))
    return out


PC_HEALTH_LOCK, PC_HEALTH = threading.Lock(), {"entry": None}    # entry: (hour, reading, reuse_until or None)
PC_HEALTH_RETRY_S = 60      # a failed lookup is retried at most once a minute, never on every request
PC_HEALTH_LATE_S = 300      # the hour's candle was not published yet: use the previous bar, look again after 5 minutes


def _pc_health_source(hour):
    """The live check's market health (live_health) on Delta's hourly BTC mark, at the latest bar at or before `hour`.
    The same inputs as the model check: forward.market(bar), under FWD_LOCK. Takes seconds, so precheck_health caches it."""
    import forward
    with FWD_LOCK:
        und = forward.market(hour)
        bar = max(x for x in und if x <= hour)
        return dict(live_health(und, bar), bar=bar)


PC_HEALTH_SOURCE = _pc_health_source    # tests replace this; it is called only by precheck_health


def precheck_health(now=None):
    """Market health for POST /api/v1/precheck: computed at most once per hourly bar, under a lock, and cached. The
    first precheck of a bar pays for it; every other call reads the cache. A failed lookup is cached as
    {"error": ...} for PC_HEALTH_RETRY_S, and precheck reports the layer as unavailable instead of blocking on it."""
    now = time.time() if now is None else now
    hour = int(now) - int(now) % 3600
    e = PC_HEALTH["entry"]
    if e and e[0] == hour and (e[2] is None or now < e[2]):
        return e[1]
    with PC_HEALTH_LOCK:
        e = PC_HEALTH["entry"]
        if e and e[0] == hour and (e[2] is None or now < e[2]):      # another thread computed it while we waited
            return e[1]
        t = time.perf_counter()
        try:
            h = dict(PC_HEALTH_SOURCE(hour))
            h.update(computed_utc=round(time.time()), compute_ms=round((time.perf_counter() - t) * 1000))
            e = (hour, h, now + PC_HEALTH_LATE_S if h.get("bar") is not None and h["bar"] < hour else None)
        except Exception as ex:
            e = (hour, {"error": f"market-health lookup failed ({type(ex).__name__}: {str(ex)[:160]})",
                        "failed_utc": round(time.time())}, now + PC_HEALTH_RETRY_S)
        PC_HEALTH["entry"] = e
        return e[1]


def paper_order(bot):
    """What Sentinel v3 would say right now to one bot entry, on the latest recorded Delta quotes. Paper only.
    Recomputed when a newer snapshot exists; otherwise (or offline) the last saved receipt, with its time."""
    import forward
    import study
    from replay2 import BOTS, BUDGET, SCEN
    from tqe import Engine
    spec = next((b for b in BOTS if b["name"] == bot), None)
    if spec is None:
        return {"error": "unknown bot"}
    saved_f = STATE / "forward" / "paper_order.json"
    saved = (json.loads(saved_f.read_text()) if saved_f.exists() else None) or _read("forward/paper_order.json") or {}
    with FWD_LOCK:
        try:
            snap, qsrc = fresh_snapshot()
            if snap is None:
                raise RuntimeError("no recorded quotes (run record_quotes.py)")
            if bot in PAPER and PAPER[bot]["snapshot_t"] == snap["t"]:
                return PAPER[bot]
            bar = snap["t"] - snap["t"] % 3600
            und = forward.market(bar)
            bar = max(x for x in und if x <= bar)
            S = und[bar]
            o = exec_cost.choose(snap, spec)
            if o is None:
                raise RuntimeError("no listed expiry qualifies for this bot at the latest snapshot")
            q = {k: snap["quotes"][o[k][1]] for k in "CP"}
            if not all(q[k]["mark"] for k in "CP"):
                raise RuntimeError("an option in this entry has no mark price")
            legs = tuple((k, o[k][0], q[k]["mark"]) for k in "CP")
            tq = Engine(und).assess(bar, S, legs, o["settle"])
            ex = exec_cost.assess(snap, exec_cost.bot_legs(o), edge_usd=tq.get("expected_pnl"))
            unit = study.scen_pnl([{"kind": k, "K": K, "settle": o["settle"], "qty": -1.0, "last": m} for k, K, m in legs], S, bar)
            st = forward.load_state() if forward.STATE.exists() else None
            book = []
            if st:
                for b in st["bots"].values():
                    for L in b["legs"]:
                        m = (snap["quotes"].get(L["sym"]) or {}).get("mark") or L["last"]
                        book.append(dict(L, last=m))
            base = study.scen_pnl(book, S, bar) if book else [0.0] * len(SCEN)
            h = live_health(und, bar)
            res = {"ok": True, "bot": bot, "snapshot_t": snap["t"], "bar": bar, "spot_mark": S, "computed_utc": time.time(),
                   "entry": {"call": o["C"][1], "put": o["P"][1], "settle": o["settle"], "hours": round((o["settle"] - bar) / 3600, 1),
                             "marks": {k: q[k]["mark"] for k in "CP"}, "bids": {k: q[k]["best_bid"] for k in "CP"},
                             "asks": {k: q[k]["best_ask"] for k in "CP"}},
                   "health": h, "tqe": tq, "exec_cost": ex, "scenarios": SCEN, "unit": unit, "base": base,
                   "book_legs": len(book), "book_source": "forward test v3 book (paper)" if book else "empty book",
                   "default_budget": BUDGET, "source": "live: " + QSRC_TEXT[qsrc]}
            PAPER[bot] = res
            saved[bot] = res
            saved_f.parent.mkdir(parents=True, exist_ok=True)
            saved_f.write_text(json.dumps(saved))
            return res
        except Exception as e:
            if bot in saved:
                return dict(saved[bot], source=f"saved receipt (could not recompute: {type(e).__name__}: {str(e)[:120]})")
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}


WHATIF = {}


def model_whatif(bot, iv_pts):
    """The frozen v3 model's verdict on this bot's live entry if every option's implied vol moved by iv_pts.
    Each leg's mark is repriced with Black-Scholes at (its IV solved from the mark + iv_pts). The model, its
    parameters and the price history it reads are unchanged; iv_pts = 0 returns the paper order's own verdict."""
    import forward
    import supervisor as sv
    from tqe import Engine
    base = paper_order(bot)
    if not base.get("ok") or not base.get("tqe"):
        return {"ok": False, "error": base.get("error") or "no model assessment available"}
    out = {"ok": True, "bot": bot, "iv_pts": iv_pts, "snapshot_t": base["snapshot_t"], "health": base.get("health"),
           "source": base.get("source"), "computed_utc": base.get("computed_utc")}
    if abs(iv_pts) < 1e-9:
        return dict(out, tqe=base["tqe"])
    key = (bot, base["snapshot_t"], iv_pts)
    if key not in WHATIF:
        e, bar, S = base["entry"], base["bar"], base["spot_mark"]
        T = (e["settle"] - bar) / sv.YEAR_S
        legs = []
        for k, sym in (("C", e["call"]), ("P", e["put"])):
            K = float(sym.split("-")[2])
            iv, why = sv.solve_iv(e["marks"][k], S, K, T, k)
            if iv is None:
                return {"ok": False, "error": f"{sym}: {why}"}
            legs.append((k, K, sv.bs(S, K, T, max(0.01, iv + iv_pts / 100), k)))
        with FWD_LOCK:
            tq = Engine(forward.market(bar)).assess(bar, S, tuple(legs), e["settle"])
        WHATIF[key] = dict(tq, scenario_marks={k: round(float(m), 2) for k, _, m in legs})
        if len(WHATIF) > 200:
            WHATIF.pop(next(iter(WHATIF)))
    return dict(out, tqe=WHATIF[key], computed_utc=time.time())


LIVEQ = {"snap": None, "at": 0.0}
QSRC_TEXT = {"recorded": "Delta India option quotes, recorded every 5 minutes by record_quotes.py",
             "direct": "Delta India option quotes, read just now from Delta's public tickers API (no key)",
             "stale": "Delta India option quotes from the last recording: a direct read from Delta failed just now"}


def fresh_snapshot():
    """(snapshot, source). The recorder's latest line when it is under 15 minutes old; otherwise a direct read of
    Delta India's public tickers (no key), cached for 60 s. The hosted copy records nothing, so it reads Delta."""
    import forward
    import record_quotes
    snap = forward.latest_snapshot()
    if snap and time.time() - snap["t"] < 900:
        return snap, "recorded"
    if LIVEQ["snap"] and time.time() - LIVEQ["at"] < 60:
        return LIVEQ["snap"], "direct"
    try:
        t = int(time.time())
        rows = record_quotes.snapshot()
        new = exec_cost.parse_snapshot({"t": t, "cols": ["symbol", "strike", "mark", "spot", "oi", *record_quotes.FIELDS,
                                                         "ts_us"], "rows": rows})
        if not new.get("spot"):
            raise RuntimeError("no BTC option quotes returned")
        LIVEQ.update(snap=new, at=time.time())
        return new, "direct"
    except Exception:
        return snap, "stale"


def sup_presets():
    """Books for the portfolio supervisor: one built from the latest recorded Delta India quotes (live data, hypothetical
    book), plus three historical books rebuilt from the audited v3 run (build_supervisor_presets.py)."""
    import forward
    from replay2 import BOTS
    out = []
    try:
        snap, qsrc = fresh_snapshot()
        if snap is None or not snap.get("spot"):
            raise RuntimeError("no recorded quotes")
        legs = {}
        for spec in BOTS:
            o = exec_cost.choose(snap, spec)
            if o is None:
                raise RuntimeError(f"no listed expiry for {spec['name']}")
            legs[spec["name"]] = []
            for k in "CP":
                K, sym = o[k]
                qq = snap["quotes"][sym]
                if not qq.get("mark"):
                    raise RuntimeError(f"{sym} has no mark price")
                legs[spec["name"]].append({"id": sym, "bot": spec["name"], "type": "option", "kind": k, "K": K, "settle": o["settle"],
                                           "mark": qq["mark"], "bid": qq.get("best_bid"), "ask": qq.get("best_ask"), "sym": sym})
        age = time.time() - snap["t"]
        out.append({"id": "live", "kind": "live quotes, hypothetical book",
                    "title": "Latest Delta India quotes: the strangle bot holds 1 BTC, the straddle bot asks to sell 1 BTC",
                    "t0": snap["t"], "S0": snap["spot"], "quote_age_s": round(age), "budget": 1500,
                    "positions": [dict(L, qty=-1.0) for L in legs["Strangle 7d"]],
                    "order": {"bot": "Straddle 3d", "qty": 1.0, "legs": [dict(L, side="sell") for L in legs["Straddle 3d"]]},
                    "source": QSRC_TEXT[qsrc], "stale": age > 1800})
    except Exception as e:
        out.append({"id": "live", "error": f"live book unavailable: {type(e).__name__}: {e}"})
    out += _read("supervisor_presets.json") or []
    return {"presets": out, "now": time.time()}


def order_payloads(req):
    """The exact POST /v2/orders bodies for an action the trader is looking at, built by the same validator the testnet
    client sends with (delta_testnet.validate_order). Preview only: nothing is sent from here."""
    import re
    legs = req.get("legs") if isinstance(req, dict) else None
    if not isinstance(legs, list) or not 1 <= len(legs) <= 12:
        raise ValueError("legs must be a list of 1 to 12 orders")
    tag = re.sub(r"[^A-Za-z0-9]", "", str(req.get("tag") or "p"))[:8] or "p"
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and np.isfinite(x)
    out = []
    for i, L in enumerate(legs):
        if not isinstance(L, dict):
            raise ValueError("each leg must be an object")
        sym, side, qty = L.get("sym"), L.get("side"), L.get("btc")
        if not num(qty) or not 0 < qty <= 50:
            raise ValueError("btc must be a number from 0.001 to 50")
        n = round(qty * 1000)                          # Delta India BTC options: 1 contract = 0.001 BTC
        if n < 1:
            continue
        px = L.get("bid") if side == "sell" else L.get("ask")
        px = px if num(px) and px > 0 else None
        otype, ro, cid = ("limit_order" if px else "market_order"), L.get("reduce_only") is True, f"sn_{tag}_{i}"
        note = None
        try:
            body = dt.validate_order(sym, side, n, otype, px, ro, cid)
        except dt.DeltaError as e:
            if e.code != "size_cap":
                out.append({"sym": sym, "error": e.message})
                continue
            body = dict(dt.validate_order(sym, side, 1, otype, px, ro, cid), size=n)
            note = (f"preview only: this demo sends only BTCUSD perpetual orders to testnet, at most "
                    f"{dt.MAX_ORDER_CONTRACTS} contracts per call")
        out.append({"body": body, "btc": n / 1000, "price": ("recorded best bid" if side == "sell" else "recorded best ask")
                    if px else "no recorded quote: market order", "note": note})
    return {"ok": True, "endpoint": "POST /v2/orders", "sent": False, "orders": out}


MON = {}


def monitor_view():
    """Post-entry monitor on the forward test's open books, marked at the latest recorded quotes. Alerts only."""
    import copy
    import forward
    import monitor
    snap = forward.latest_snapshot()
    if snap is None:
        return {"error": "no recorded quotes (run record_quotes.py)"}
    t = snap["t"]
    if not forward.STATE.exists():
        return {"t": t, "books": {}, "note": "No open positions: the forward test has not admitted an entry yet."}
    st = forward.load_state()
    with FWD_LOCK:
        if t not in MON:
            try:
                bar = t - t % 3600
                und = forward.market(bar)
                bar = max(x for x in und if x <= bar)
                MON.clear(); MON[t] = {"S": und[bar], "health": forward.health_state(und, bar), "source": "BTC mark candle"}
            except Exception as e:                       # offline: spot from the quote snapshot, no health
                MON.clear(); MON[t] = {"S": snap["spot"], "health": None,
                                       "source": f"spot from the quote snapshot (no candle: {type(e).__name__})"}
        m = MON[t]
    books = {}
    for bn in forward.BOOKS:
        book = copy.deepcopy(st.get(bn, {}))
        for b in book.values():
            for L in b["legs"]:
                q = snap["quotes"].get(L["sym"])
                if q and q["mark"]:
                    L["last"] = q["mark"]
        rule = forward.FIXED_BOOKS[bn]["stop"] if bn in forward.FIXED_BOOKS else "scaled"
        stress, alerts = monitor.check(book, m["S"], t, m["health"] if bn in ("bots", "v2_shadow") else None, stop_rule=rule)
        books[bn] = {"stress": stress, "alerts": alerts, "open_legs": sum(len(b["legs"]) for b in book.values())}
    return {"t": t, "spot": m["S"], "spot_source": m["source"], "health": m["health"], "books": books}


_LIVE = {"snap": None}
LIVE_REUSE_S = 120                       # bars are hourly; a read under 2 minutes old is served again instead of refetched


def live_cached():
    """The last good snapshot, at once, so the page never waits on a blank panel. Labelled as a past snapshot."""
    snap = _LIVE["snap"]
    if snap is None:
        for f in (STATE / "live_cache.json", HERE / "data" / "live_cache.json"):
            if f.exists():
                snap = json.loads(f.read_text())
                break
    if not snap:
        return {"ok": False, "error": "no snapshot yet"}
    return dict(snap, source="last saved snapshot", provisional=True)


def live_snapshot():
    """Current health on Delta's latest MARK:BTCUSD bars + ATM straddle from the live chain. Falls back to cache."""
    cache = STATE / "live_cache.json"
    if not cache.exists() and (HERE / "data" / "live_cache.json").exists():
        cache = HERE / "data" / "live_cache.json"
    if _LIVE["snap"] and time.time() - _LIVE["snap"]["fetched"] < LIVE_REUSE_S:
        return _LIVE["snap"]
    try:
        import requests
        from health import MarketHealth
        end = int(time.time()); start = end - 125 * 86400
        rows = []
        s = start
        while s < end:
            e = min(end, s + 2000 * 3600)
            rows += requests.get("https://api.india.delta.exchange/v2/history/candles",
                                 params=dict(resolution="1h", symbol="MARK:BTCUSD", start=s, end=e), timeout=10).json()["result"]
            s = e
        bars = sorted({r["time"] + 3600: r["close"] for r in rows}.items())
        bars = [b for b in bars if b[0] <= end]
        closes = np.array([c for _, c in bars]); n = len(closes)
        mh = MarketHealth(closes, slice(n - 90 * 24 - 1, n - 30 * 24 - 1), slice(n - 30 * 24 - 1, n - 1))
        h = mh.at(n - 1)
        chain = requests.get("https://api.india.delta.exchange/v2/tickers",
                             params=dict(contract_types="call_options,put_options", underlying_asset_symbols="BTC"), timeout=10).json()["result"]
        spot = float(chain[0]["spot_price"])
        exp = sorted({c["symbol"].split("-")[-1] for c in chain}, key=lambda d: (d[4:], d[2:4], d[:2]))
        best = None
        for d in exp:
            legs = [c for c in chain if c["symbol"].endswith(d)]
            if not legs:
                continue
            K = min({float(c["strike_price"]) for c in legs}, key=lambda k: abs(k - spot))
            pair = [c for c in legs if float(c["strike_price"]) == K]
            if len(pair) == 2:
                best = {"expiry": d, "strike": K, "legs": [{"symbol": c["symbol"], "mark": float(c["mark_price"]),
                                                            "iv": float(c["quotes"]["mark_iv"]), "delta": float(c["greeks"]["delta"]),
                                                            "gamma": float(c["greeks"]["gamma"]), "vega": float(c["greeks"]["vega"])} for c in pair]}
                if d != exp[0]:
                    break
        snap = {"ok": True, "fetched": end, "bar_time": bars[-1][0], "spot": spot, "health": h,
                "history": [{"t": t, "c": c} for t, c in bars[-24 * 7:]], "straddle": best, "source": "live Delta India API"}
        _LIVE["snap"] = snap
        try:
            (STATE / "live_cache.json").write_text(json.dumps(snap))
        except OSError:
            pass
        return snap
    except Exception as e:
        if cache.exists():
            snap = json.loads(cache.read_text()); snap["source"] = f"cached snapshot (offline: {type(e).__name__})"
            return snap
        return {"ok": False, "error": str(e)}

# ---- Delta India TESTNET (Demo account) with the trader's own key; every write needs a click ------------------------
import secrets
import delta_testnet as dt

TNS = {"client": None, "product": None, "plans": {}, "writes": [], "cred_source": None, "last_ok": None,
       "last_error": None}
PLAN_TTL_S, WRITE_WINDOW_S, MAX_WRITES = 300, 600, 30
# Outside the repo, owner-only. Never read on a hosted copy. The file holds two lines: NAME=value.
CRED_FILE = Path(os.environ.get("SENTINEL_TESTNET_ENV_FILE") or Path.home() / ".sentinel" / "testnet.env")


def testnet_creds():
    """(key, secret, source). The environment wins; otherwise CRED_FILE if only its owner can read it."""
    k, s = os.environ.get(dt.ENV_KEY), os.environ.get(dt.ENV_SECRET)
    if k and s:
        return k, s, "environment"
    if os.environ.get("SENTINEL_HOSTED"):
        return None, None, "none"
    try:
        mode = CRED_FILE.stat().st_mode
    except OSError:
        return None, None, "none"
    if mode & 0o077:
        return None, None, f"ignored {CRED_FILE.name}: other users can read it (run chmod 600 on it)"
    vals = {}
    for line in CRED_FILE.read_text().splitlines():
        name, eq, v = line.partition("=")
        if eq and not name.lstrip().startswith("#"):
            vals[name.strip().removeprefix("export ").strip()] = v.strip().strip("'\"")
    k, s = vals.get(dt.ENV_KEY), vals.get(dt.ENV_SECRET)
    return (k, s, "file") if k and s else (None, None, f"{CRED_FILE.name} is missing a value")


def tn():
    c = TNS["client"]                       # re-check while unconfigured, so adding the file needs no restart
    if c is None or (not c.configured() and TNS["cred_source"] is not None):
        k, s, TNS["cred_source"] = testnet_creds()
        TNS["client"] = dt.TestnetClient(api_key=k, api_secret=s) if k and s else dt.TestnetClient(api_key="", api_secret="")
    return TNS["client"]


def tn_product():
    if TNS["product"] is None:
        p = tn().product("BTCUSD")
        TNS["product"] = {"id": int(p["id"]), "cv": float(p["contract_value"])}
    return TNS["product"]


def tn_err(e):
    return f"{e.code}: {e.message}" if isinstance(e, dt.DeltaError) else f"{type(e).__name__}"


def tn_position():
    return int(float((tn().positions(tn_product()["id"]) or {}).get("size") or 0))


def tn_status():
    st = tn().status()
    out = {"configured": st["configured"], "key_tail": st["key_last4"], "base_url": st["base_url"],
           "max_order_contracts": st["max_order_contracts"], "passcode_required": bool(WRITE_TOKEN),
           "writes_off": bool(os.environ.get("SENTINEL_HOSTED")) and not WRITE_TOKEN}
    out.update(environment="Delta Exchange India testnet (Demo account); production hosts are refused in code",
               credentials=TNS["cred_source"] if TNS["cred_source"] else ("injected" if st["configured"] else "none"),
               last_ok=TNS["last_ok"], last_error=TNS["last_error"])
    if not st["configured"]:
        return out
    try:
        out["position"] = tn_position()                       # signed read: proves the key works from this IP
        out["open_orders"] = tn().open_orders(tn_product()["id"])
        out["mark"] = (tn().ticker("BTCUSD") or {}).get("mark_price")
        TNS["last_ok"], TNS["last_error"] = time.time(), None
        if not os.environ.get("SENTINEL_HOSTED"):             # balances only on the local copy, never to visitors
            try:
                w = tn().wallet_balances()
                out["balances"] = [{"asset": b.get("asset_symbol"), "available": b.get("available_balance"),
                                    "balance": b.get("balance")} for b in w["balances"]
                                   if isinstance(b, dict) and float(b.get("balance") or 0)]
                out["net_equity"] = w["net_equity"]
            except Exception as e:
                out["balances_error"] = tn_err(e)
        out["last_ok"], out["last_error"] = TNS["last_ok"], None
        out["authenticated"] = True
    except Exception as e:
        out["error"] = TNS["last_error"] = tn_err(e)
        out["last_error"] = out["error"]
        out["authenticated"] = False
    return out


CONN = {"at": 0.0, "testnet": None}


def tn_error_kind(err):
    """A short, key-free label for a testnet failure (the full message stays on the local Order gate tab)."""
    e = (err or "").lower()
    if "whitelist" in e or "ip_" in e or "ip address" in e:
        return "IP not whitelisted for this key"
    if "signature" in e or "expired" in e:
        return "signature or clock problem"
    if "api_key" in e or "api key" in e or "unauthor" in e or "401" in e:
        return "key rejected"
    if "connection" in e or "timeout" in e:
        return "network"
    return "error"


def conn_view():
    """Connection strip for every visitor: real backend state, with no account details and no key.
    The testnet login is re-checked at most once a minute (one signed read)."""
    now = time.time()
    if CONN["testnet"] is None or now - CONN["at"] >= 60:
        c = tn()
        t = {"configured": c.configured(), "authenticated": None, "error_kind": None}
        if c.configured():
            try:
                tn_position()
                TNS["last_ok"], TNS["last_error"] = time.time(), None
                t["authenticated"] = True
            except Exception as e:
                TNS["last_error"] = tn_err(e)
                t.update(authenticated=False, error_kind=tn_error_kind(TNS["last_error"]))
        CONN.update(at=now, testnet=t)
    t = dict(CONN["testnet"], last_ok=TNS["last_ok"], checked=CONN["at"])
    try:
        snap, qsrc = fresh_snapshot()
        q = {"age_s": round(now - snap["t"]) if snap else None, "source": qsrc}
    except Exception as e:
        q = {"age_s": None, "source": f"unavailable ({type(e).__name__})"}
    hosted = bool(os.environ.get("SENTINEL_HOSTED"))
    if t["authenticated"]:
        env = "Delta India testnet (Demo account) · an order goes only after a click · production refused in code"
    elif t["configured"]:
        env = (f"Paper only until the Delta testnet login works ({t['error_kind'] or 'error'})"
               + ("; add this network's IP to the key's trusted IPs on Delta" if t["error_kind"] == "IP not whitelisted for this key" else ""))
    elif hosted:
        env = ("Paper only on this hosted copy: Delta accepts the trading key only from a whitelisted Indian IP, "
               "so testnet orders run on the team laptop")
    else:
        env = "Paper only: no Delta testnet key on this server"
    return {"testnet": t, "quotes": q, "environment": env, "hosted": hosted, "now": now}


def tn_sync(budget=None):
    """Make the gate's account the real testnet account: position from Delta, stress per contract at -5% from the mark."""
    pos = tn_position()
    mark = float((tn().ticker("BTCUSD") or {}).get("mark_price") or 0)
    lpl = round(tn_product()["cv"] * mark * 0.05, 4) or 100.0
    if budget is None:
        budget = CON.execute("SELECT budget FROM state WHERE account='demo'").fetchone()[0]
    CON.execute("UPDATE state SET position=?, working=0, budget=?, loss_per_lot=? WHERE account='demo'", (pos, float(budget), lpl))
    CON.execute("DELETE FROM strategy WHERE account='demo'")    # re-armed on the venue's real position
    return {"ok": True, "position": pos, "loss_per_lot": lpl, "budget": float(budget), "mark": mark}


def tn_store(plan):
    now = time.time()
    for k in [k for k, v in TNS["plans"].items() if now - v["t"] > PLAN_TTL_S]:
        TNS["plans"].pop(k, None)
    pid = secrets.token_hex(5)
    TNS["plans"][pid] = {"t": now, "plan": plan}
    return dict(plan, plan_id=pid)


def tn_write_allowed():
    now = time.time()
    TNS["writes"] = [t for t in TNS["writes"] if now - t < WRITE_WINDOW_S]
    if len(TNS["writes"]) >= MAX_WRITES:
        return False
    TNS["writes"].append(now)
    return True


def tn_confirm(pid):
    rec = TNS["plans"].pop(pid, None) if isinstance(pid, str) else None
    if not rec or time.time() - rec["t"] > PLAN_TTL_S:
        return {"ok": False, "error": "plan not found or expired (plans last 5 minutes and are used once): propose it again"}
    if not tn_write_allowed():
        return {"ok": False, "error": f"rate limit: at most {MAX_WRITES} testnet writes per {WRITE_WINDOW_S // 60} minutes"}
    res = dt.execute(tn(), rec["plan"]["orders"])
    rows = [{"ok": r["status"] == "sent", "side": r.get("side"), "size": r.get("size"), "order_id": r.get("order_id"),
             "state": r.get("state"), "error": (r.get("error") or {}).get("message") or r.get("reason")} for r in res["results"]]
    out = {"ok": res["ok"], "sent": res["sent"], "results": rows}
    try:
        out["position"] = tn_sync()["position"]
    except Exception as e:
        out["sync_error"] = tn_err(e)
    return out


def tn_hedge(size_btc):
    if isinstance(size_btc, bool) or not isinstance(size_btc, (int, float)) or not 0 < size_btc <= 0.05:
        return {"error": "straddle size must be between 0.001 and 0.05 BTC"}
    lv = live_snapshot()
    s = lv.get("straddle") if lv.get("ok") else None
    if not s:
        return {"error": "no live ATM straddle available from Delta right now"}
    d_opt = -size_btc * sum(L["delta"] for L in s["legs"])          # short call + short put
    perp, cv = 0, 0.001
    if tn().configured():
        try:
            perp, cv = tn_position(), tn_product()["cv"]
        except Exception as e:
            return {"error": f"could not read the testnet position: {tn_err(e)}"}
    net = d_opt + perp * cv
    plan = dt.hedge_plan(round(net, 6), cv, dt.MAX_ORDER_CONTRACTS, hedge_id=f"h{int(time.time())}")
    plan["action"] = "hedge" if plan["orders"] else plan["action"]
    explain = (f"Short {size_btc:g} BTC ATM straddle, strike {s['strike']:,.0f}, expiry {s['expiry']} ({lv['source']}): "
               f"delta {d_opt:+.4f} BTC. " + (f"Testnet perpetual position {perp:+d} contracts = {perp * cv:+.4f} BTC. "
               if tn().configured() else "No testnet account connected, so no perpetual position is counted. ")
               + f"Net {net:+.4f} BTC.")
    out = tn_store(plan) if plan["orders"] and tn().configured() else dict(plan)
    if plan["orders"] and not tn().configured():
        explain += " Connect a testnet key to send this hedge."
    out["explain"] = explain
    return out


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def end_headers(self):                     # the page changes during the event: never serve a stale copy from the browser cache
        self.send_header("cache-control", "no-cache")
        super().end_headers()

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path.startswith("/api/"):
            with LOCK:
                tick()
        if u.path == "/api/replays":
            return self._json(json.loads((HERE / "data" / "replays" / "index.json").read_text()))
        if u.path == "/api/replay":
            rid = q.get("id", ["crash"])[0]
            if not all(ch.isalnum() or ch == "-" for ch in rid):
                return self._json({"error": "bad id"}, 400)
            f = HERE / "data" / "replays" / f"{rid}.json"
            return self._json(json.loads(f.read_text())) if f.exists() else self._json({"error": "unknown window"}, 404)
        if u.path == "/api/receipts":
            f = HERE / "data" / "receipts.json"
            rid = q.get("id", ["crash"])[0]
            d = json.loads(f.read_text()) if f.exists() else {}
            return self._json(d.get(rid, {"receipts": []}))
        if u.path == "/api/audit":
            def rd(n):
                f = HERE / "data" / n
                return json.loads(f.read_text()) if f.exists() else None
            au, ab, ag = rd("audit_gate.json"), rd("ablation_bocpd.json"), rd("ablation_bocpd_aggregate.json")
            if au:
                wk = [w for w in au["windows"] if w["window"] != "crash"]
                au = dict(au["summary"], hours_over_budget=sum(w["hours_over_budget"] for w in wk),
                          peak_stress=max(w["peak_stress"] for w in wk))
            return self._json({"audit": au, "bocpd": ab and {"summary": ab["summary"], "trace": ab["trace_19nov"]},
                               "bocpd_aggregate": ag})
        if u.path == "/api/delta_case":
            d = _read("delta_case.json")
            ce = _read("corrected_evidence.json")
            if d and ce:                      # same end time for every policy (A ran 36 h longer in delta_case.json)
                for r in d["policies"]:
                    c = ce["policies"].get(r["key"])
                    if c:
                        r.update(final_equity=c["equity_end"], pnl=round(c["equity_end"] - d["account_usd"], 2), return_pct=c["return_pct"],
                                 max_drawdown_pct=c["mdd_pct"], delta_fees_usd=c["delta_fees_usd"], option_notional_usd=c["option_notional_usd"])
                by = {r["key"]: r for r in d["policies"]}
                a, e = by["A_unmanaged"], by["E_v3_tqe"]
                d["headline"].update(capital_kept_usd=round(e["final_equity"] - a["final_equity"], 2),
                                     fees_given_up_usd=round(a["delta_fees_usd"] - e["delta_fees_usd"], 2),
                                     volume_given_up_pct=round((1 - e["option_notional_usd"] / a["option_notional_usd"]) * 100, 1))
                d["common_end_utc"], d["start_utc"] = ce["common_end_utc"], ce.get("start_utc")
                d["months"] = round((ce["common_end_ts"] - 1789603200) / (30.4375 * 86400), 3)
                d["caveats"].insert(0, f"All policies are measured to the same end time ({ce['common_end_utc']}); the unmanaged account "
                                       "still had one straddle open then.")
            return self._json(d or {"error": "not generated (run delta_case.py)"})
        if u.path == "/api/corrected":
            return self._json(_read("corrected_evidence.json") or {"error": "not generated"})
        if u.path == "/api/marketplace":                   # Delta's public strategy list (GET, no keys): live, cached 15 min, else snapshot
            import marketplace
            return self._json(marketplace.view())
        if u.path == "/api/marketplace/xray":              # each live strategy's open positions under Sentinel's stress set (GET, no keys)
            import xray
            return self._json(xray.view())
        if u.path == "/api/study":
            f = HERE / "data" / "study_summary.json"
            return self._json(json.loads(f.read_text()) if f.exists() else {"error": "not generated"})
        if u.path == "/api/live":
            return self._json(live_cached() if parse_qs(u.query).get("cached") == ["1"] else live_snapshot())
        if u.path == "/api/testnet" and (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower() not in ALLOWED_HOSTS:
            return self._json({"error": "request refused: unknown host"}, 403)   # account details only for our own hosts
        if u.path == "/api/testnet":
            return self._json(tn_status())
        if u.path == "/api/conn":
            return self._json(conn_view())
        if u.path == "/api/exec_cost":
            return self._json(exec_cost_view())
        if u.path == "/api/v2":
            return self._json(study_v2_view())
        if u.path == "/api/v3":
            return self._json(study_v3_view())
        if u.path == "/api/monitor":
            return self._json(monitor_view())
        if u.path == "/api/forward":
            return self._json(forward_view())
        if u.path == "/api/sup/model":
            q = parse_qs(u.query)
            try:
                iv = float((q.get("iv") or ["0"])[0])
                if not -20 <= iv <= 40:
                    raise ValueError
            except ValueError:
                return self._json({"ok": False, "error": "iv must be a number from -20 to 40 (points)"}, 400)
            return self._json(model_whatif((q.get("bot") or [""])[0], round(iv)))
        if u.path == "/api/paper_order":
            return self._json(paper_order(q.get("bot", ["Straddle 3d"])[0]))
        if u.path in ("/api/study/health", "/api/study/flow"):    # pre-registered audit studies (research/audit2)
            name = {"/api/study/health": "health_event_study.json", "/api/study/flow": "admission_flow.json"}[u.path]
            try:
                return self._json(json.loads((HERE / "research/audit2/out" / name).read_text()))
            except (OSError, ValueError):
                return self._json({"error": "study not generated on this server"})
        if u.path == "/api/v1/benchmark":                      # N synthetic signals through the real precheck: outside LOCK
            import benchmark
            try:
                return self._json(benchmark.run((q.get("n") or ["1000"])[0], (q.get("seed") or ["7"])[0]))
            except benchmark.Busy as e:
                return self._json({"ok": False, "error": str(e)}, 429)
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)}, 400)
        if u.path == "/api/v1/precheck":                       # GET: what the POST does, plus the measured load test
            lt = None
            try:
                lt = json.loads((HERE / "research/audit2/out/precheck_load.json").read_text())
            except (OSError, ValueError):
                pass
            e = PC_HEALTH["entry"]                     # the cached reading only: a GET never computes it
            return self._json({
                "api": "sentinel.precheck.v1", "method": "POST", "doc": "docs/PRECHECK_API.md",
                "layers": {
                    "budget_rule": "every call: reprices the book and the order under the stress scenarios and keeps "
                                   "the largest size that fits the budget",
                    "market_health_lock": "every call, from a reading computed at most once per hourly bar and cached; "
                                          "locked and the order adds risk: BLOCK, with allowed_if_unlocked. If the "
                                          "lookup fails the layer reads 'unavailable' with the error and does not block",
                    "ai_trade_quality": "not in v1: the forecast and its 10,000 simulated paths take seconds per order"},
                "reasons": ["MARKET_HEALTH_LOCK", "OVER_BUDGET", "STALE_QUOTES", "STALE_SIGNAL", "BAD_REQUEST",
                            "SIGNAL_ID_CONFLICT"],
                "market_health_cached": dict(e[1], hour=e[0]) if e else None,
                "load_test": lt})
        if u.path == "/api/sup/presets":
            return self._json(sup_presets())
        if u.path == "/api/sup/orders":
            try:
                return self._json(order_payloads(json.loads(q.get("q", ["{}"])[0])))
            except (ValueError, TypeError) as e:
                return self._json({"ok": False, "error": str(e)}, 400)
        if u.path == "/api/sup/eval":
            import supervisor
            try:
                req = json.loads(q.get("q", ["{}"])[0])
                if not isinstance(req, dict):
                    raise supervisor.Invalid("q must be a JSON object")
                t0 = time.time()
                res = supervisor.evaluate(req)
                res["compute_ms"] = round((time.time() - t0) * 1000, 1)
                return self._json(res)
            except supervisor.Invalid as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            except ValueError as e:
                return self._json({"ok": False, "error": f"bad request: {e}"}, 400)
            except Exception as e:                       # malformed shapes must never drop the connection
                return self._json({"ok": False, "error": f"bad request ({type(e).__name__}): check the book and order fields"}, 400)
        if u.path == "/api/breakeven":
            import supervisor
            try:
                qb = parse_qs(u.query, keep_blank_values=True)
                def g(k, d):
                    if k in qb and not qb[k][0].strip():
                        raise supervisor.Invalid(f"{k.replace('_', ' ')} is empty: enter a number")
                    return qb.get(k, [d])[0]
                return self._json(dict(supervisor.breakeven(g("fee_without", "250"), g("fee_with", "35"), g("months_without", "6"),
                                                            g("months_with", "12"), g("traders", "1000")), ok=True))
            except supervisor.Invalid as e:
                return self._json({"ok": False, "error": str(e)}, 400)
        if u.path in ("/api/cohort", "/api/cohort/sensitivity"):   # measured drawdowns -> survival -> lifetime fees
            import cohort
            try:
                g = lambda k, d: (q.get(k) or [d])[0]
                if u.path == "/api/cohort":
                    return self._json(cohort.cohort(g("quit_drawdown", "50"), g("base_churn", "3"), g("horizon_months", "24"),
                                                    g("traders", "1000"), g("seed", "17"), g("market", "measured")))
                return self._json(cohort.sensitivity(g("base_churn", "3"), g("horizon_months", "24"), g("seed", "17"),
                                                     g("market", "measured")))
            except cohort.Invalid as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            except (OSError, KeyError, ValueError):
                return self._json({"ok": False, "error": "order-flow study not generated on this server"})
        if u.path == "/api/ledger":
            with LOCK:
                st = CON.execute("SELECT position, working, locked, budget, loss_per_lot, feed_ts FROM state").fetchone()
                return self._json({"ledger": gate.ledger(CON), "state": dict(zip(
                    ["position", "working", "locked", "budget", "loss_per_lot", "feed_ts"], st)),
                    "strategies": gate.strategies(CON), "now": time.time()})
        return super().do_GET()

    def do_POST(self):
        u = urlparse(self.path)
        origin = self.headers.get("Origin")
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in ALLOWED_HOSTS or (origin and (urlparse(origin).hostname or "").lower() not in ALLOWED_HOSTS):
            return self._json({"error": "cross-origin request refused"}, 403)
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._json({"error": "content-type must be application/json"}, 415)   # forces a CORS preflight
        def no_const(c):
            raise ValueError(c)
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("content-length", 0) or 0), 65536)) or b"{}",
                              parse_constant=no_const)
        except (ValueError, json.JSONDecodeError):
            return self._json({"error": "bad json"}, 400)
        if u.path.startswith("/api/testnet/") and not tn().configured() and u.path != "/api/testnet/hedge":
            return self._json({"ok": False, "error": "no testnet key on this server: paper mode only"}, 409)
        if u.path in ("/api/testnet/confirm", "/api/testnet/resize", "/api/testnet/cancel"):
            if os.environ.get("SENTINEL_HOSTED") and not WRITE_TOKEN:
                return self._json({"ok": False, "error": "testnet writes are off on this hosted copy until its owner sets a "
                                   "SENTINEL_WRITE_TOKEN passcode"}, 403)
            if WRITE_TOKEN and not secrets.compare_digest(self.headers.get("X-Sentinel-Token") or "", WRITE_TOKEN):
                return self._json({"ok": False, "error": "testnet passcode missing or wrong", "need_token": True}, 403)
        if u.path == "/api/explain":                       # words Sentinel's own numbers; never changes a decision
            import explain
            try:
                return self._json(explain.explain(body.get("facts") if isinstance(body, dict) else None))
            except explain.Invalid as e:
                return self._json({"ok": False, "error": str(e)}, 400)
        if u.path == "/api/ask":                           # Ask Sentinel: answers from the decision's numbers only
            import explain
            try:
                b = body if isinstance(body, dict) else {}
                return self._json(explain.ask(b.get("facts"), b.get("question")))
            except explain.Invalid as e:
                return self._json({"ok": False, "error": str(e)}, 400)
        if u.path == "/api/v1/precheck":                   # pre-trade check for an algo platform: pure, outside the gate lock
            import precheck
            import supervisor
            if PRECHECK_KEY and not secrets.compare_digest(self.headers.get("X-Sentinel-Key") or "", PRECHECK_KEY):
                return self._json(precheck.refusal("API key missing or wrong (header X-Sentinel-Key)", "UNAUTHORIZED"), 401)
            try:                                         # health: the hourly cached lookup, read only if the budget rule runs
                return self._json(precheck.precheck(body, health=precheck_health))
            except precheck.Conflict as e:               # same signal_id, different body: never decide it twice
                return self._json(precheck.refusal(str(e), "SIGNAL_ID_CONFLICT"), 409)
            except supervisor.Invalid as e:
                return self._json(precheck.refusal(str(e)), 400)
            except Exception as e:                       # malformed shapes: refuse (BLOCK), never drop the connection
                return self._json(precheck.refusal(f"bad request ({type(e).__name__}): check the book and order fields"), 400)
        if u.path == "/api/testnet/hedge":                 # reads live data (slow): outside the gate lock
            return self._json(tn_hedge(body.get("size_btc") if isinstance(body, dict) else None))
        with LOCK:
            tick()
            if u.path == "/api/alert":
                if isinstance(body, dict) and body.pop("venue", None) == "testnet" and tn().configured():
                    try:
                        tn_sync()
                    except Exception as e:
                        return self._json({"decision": "rejected", "reason": f"could not read the testnet account ({tn_err(e)}): nothing decided"})
                    otype = body.pop("order_type", "market")
                    rec = gate.decide(CON, body)
                    plan = dt.plan_from_receipt(rec)
                    if otype == "limit" and plan["orders"]:
                        try:                                   # opening leg rests 1% away from the mark, so it can be resized
                            mark = float((tn().ticker("BTCUSD") or {}).get("mark_price"))
                            for o in plan["orders"]:
                                if not o["reduce_only"]:
                                    o["order_type"] = "limit_order"
                                    o["limit_price"] = str(round(mark * (0.99 if o["side"] == "buy" else 1.01) * 2) / 2)
                        except Exception as e:
                            plan = dict(plan, action="block", orders=[], reason=f"no mark price for a limit order ({tn_err(e)})")
                    rec["testnet_plan"] = tn_store(plan) if plan["orders"] else plan
                    return self._json(rec)
                if isinstance(body, dict):
                    body.pop("order_type", None)
                return self._json(gate.decide(CON, body))
            if u.path == "/api/testnet/sync":
                b = body.get("budget") if isinstance(body, dict) else None
                if b is not None and (isinstance(b, bool) or not isinstance(b, (int, float)) or not 0 < b < 1e7):
                    return self._json({"ok": False, "error": "bad budget"}, 400)
                try:
                    return self._json(tn_sync(b))
                except Exception as e:
                    return self._json({"ok": False, "error": tn_err(e)})
            if u.path == "/api/testnet/confirm":
                return self._json(tn_confirm(body.get("plan_id")))
            if u.path in ("/api/testnet/resize", "/api/testnet/cancel"):
                oid, size = body.get("order_id"), body.get("size")
                if not tn_write_allowed():
                    return self._json({"ok": False, "error": "rate limit reached"})
                try:
                    if u.path.endswith("resize"):
                        r = tn().edit_order(int(oid), tn_product()["id"], size)
                    else:
                        r = tn().cancel_order(int(oid), tn_product()["id"])
                    return self._json({"ok": True, "order": r})
                except (ValueError, TypeError):
                    return self._json({"ok": False, "error": "bad order id or size"}, 400)
                except Exception as e:
                    return self._json({"ok": False, "error": tn_err(e)})
            if u.path == "/api/reset":
                pos, bud = body.get("position", 3), body.get("budget", 600)
                if not (isinstance(pos, int) and -100 <= pos <= 100 and isinstance(bud, (int, float)) and 0 < bud < 1e7):
                    return self._json({"error": "bad reset values"}, 400)
                gate.reset(CON, position=pos, budget=float(bud)); FEED["stale"] = False
                gate.set_locked(CON, bool(body.get("locked", True)))
                return self._json({"ok": True})
            if u.path == "/api/feed":
                FEED["stale"] = bool(body.get("stale"))
                gate.set_feed(CON, FEED["stale"]); return self._json({"ok": True})
            if u.path == "/api/resync":
                name = body.get("strategy")
                if not (isinstance(name, str) and len(name) <= 64):
                    return self._json({"error": "bad strategy"}, 400)
                gate.resync(CON, name); return self._json({"ok": True})
            if u.path == "/api/lock":
                gate.set_locked(CON, bool(body.get("locked"))); return self._json({"ok": True})
        self._json({"error": "unknown"}, 404)


def heartbeat():
    """Keep the demo feed fresh unless the presenter marks it stale."""
    while True:
        with LOCK:
            st = CON.execute("SELECT feed_ts FROM state").fetchone()
            if st and time.time() - st[0] < 30:
                CON.execute("UPDATE state SET feed_ts=?", (time.time(),))
        time.sleep(1)


if __name__ == "__main__":
    threading.Thread(target=heartbeat, daemon=True).start()
    port = int(os.environ.get("PORT", 8800))
    print(f"Delta Sentinel on http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
