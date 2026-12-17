"""Sentinel X-ray of every live Delta strategy: its open positions repriced under Sentinel's own stress set.

Inputs, all public GETs on Delta India (no keys, no account):
- GET /v2/strategies                          each strategy's stats {subscribers, aum} and its own open positions;
- GET /v2/tickers/{symbol}                    mark price, spot, contract value, contract type, mark IV per held contract;
- GET /v2/strategies/live_analytics?duration=30d|90d   Delta's live ROI history per strategy (roi_chart buckets).

Stress set: supervisor.ADMISSION, the same pair Sentinel uses before every order: underlying -5% and +5%, each with
IV +10 pts. Futures and perpetuals move linearly with the underlying; options are repriced with supervisor.bs at the
shocked spot and IV. The loss is measured from current mark (unrealised P&L already on the book is not counted).

History: Delta's live_analytics ROI is % of a 1,000 USD initial capital and adds up bucket by bucket (each bucket's
agg_roi is the running sum). The 30d chart has one bucket per trading day; the 90d chart one per week. Days without a
bucket had no trade and count as 0.

Cached 15 minutes; if Delta does not answer, the saved snapshot (data/marketplace_xray_snapshot.json) is used with its
own fetch time; with neither, an error and no numbers.

    .venv/bin/python xray.py        # fetch once, write the snapshot, print the table
"""
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

import marketplace
import supervisor

HERE = Path(__file__).parent
SNAPSHOT = HERE / "data" / "marketplace_xray_snapshot.json"
BASE = "https://cdn.india.deltaex.org"
DURATIONS = ("30d", "90d")
LINEAR = {"perpetual_futures", "futures"}
OPTIONS = {"call_options": "C", "put_options": "P"}
TTL_S = 15 * 60
RETRY_S = 60
DAY = 86400
_LOCK = threading.Lock()
_CACHE = {"val": None, "until": 0.0}


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _expiry_unix(symbol):
    """Delta India option symbols end in DDMMYY; settlement is 12:00 UTC that day (product settlement_time)."""
    try:
        d = datetime.strptime(symbol.rsplit("-", 1)[1], "%d%m%y").replace(hour=12, tzinfo=timezone.utc)
        return d.timestamp()
    except (IndexError, ValueError):
        return None


def leg_pnl(pos, tk, scen, now):
    """Per-scenario USD P&L of one position (signed contracts) from current mark, or (None, reason)."""
    size = _f(pos.get("size"))
    cv, ctype = _f(tk.get("contract_value")), tk.get("contract_type")
    if not size or not cv:
        return None, "no size or contract value"
    if ctype in LINEAR:
        mark = _f(tk.get("mark_price"))
        if not mark:
            return None, "no mark price"
        return [size * cv * mark * ds for ds, _ in scen], None
    if ctype in OPTIONS:
        S, K = _f(tk.get("spot_price")), _f(tk.get("strike_price"))
        iv = _f((tk.get("quotes") or {}).get("mark_iv")) or _f(tk.get("mark_vol"))
        exp = _expiry_unix(pos.get("product_symbol") or "")
        if not (S and K and iv and exp):
            return None, "option fields missing (spot, strike, mark IV or expiry)"
        T, kind = max(0.0, (exp - now) / supervisor.YEAR_S), OPTIONS[ctype]
        v0 = supervisor.bs(S, K, T, iv, kind)
        return [size * cv * (supervisor.bs(S * (1 + ds), K, T, max(supervisor.IV_FLOOR, iv + dv), kind) - v0)
                for ds, dv in scen], None
    return None, f"contract type {ctype!r} not priced"


def _windows(chart, span):
    """Worst sum of bucket ROI over any window of `span` seconds that starts or ends at a bucket (days without a bucket = 0)."""
    pts = sorted((int(c["time"]), _f(c.get("roi"))) for c in chart if _f(c.get("roi")) is not None)
    if not pts:
        return None
    t0 = pts[0][0]
    starts = {t for t, _ in pts} | {max(t0, t - span + DAY) for t, _ in pts}
    return round(min(sum(r for t, r in pts if a <= t < a + span) for a in starts), 2)


def history(rows):
    """Per-strategy figures from live_analytics replies {duration: [rows]}; only fields Delta sends."""
    out = {}
    for dur, lst in rows.items():
        for r in lst or []:
            h = out.setdefault(r.get("strategy_id"), {})
            ch = r.get("roi_chart") or []
            h[dur] = {"roi_pct": _f(r.get("roi")), "max_drawdown_pct": _f(r.get("max_drawdown")),
                      "buckets": len(ch), "initial_capital": _f(r.get("initial_capital"))}
            if dur == "30d":
                h[dur]["worst_7d_window_pct"] = _windows(ch, 7 * DAY)
                h[dur]["worst_day_pct"] = min((_f(c.get("roi")) for c in ch if _f(c.get("roi")) is not None), default=None)
            if dur == "90d":
                h[dur]["worst_week_pct"] = min((_f(c.get("roi")) for c in ch if _f(c.get("roi")) is not None), default=None)
    return out


def compute(strategies, tickers, analytics, fetched_unix=None, source=None):
    scen = list(supervisor.ADMISSION)
    now = fetched_unix or time.time()
    hist = history(analytics or {})
    rows = []
    for s in strategies:
        st = s.get("stats") or {}
        aum, subs = _f(st.get("aum")), int(st.get("subscribers") or 0)
        sp = s.get("specs") or {}
        legs, cols, q, skipped = [], [], [], []
        for p in s.get("positions") or []:
            sym = p.get("product_symbol")
            pnl, why = leg_pnl(p, tickers.get(sym) or {}, scen, now) if sym in tickers else (None, "no ticker")
            if pnl is None:
                skipped.append(f"{sym}: {why}")
                continue
            cols.append(pnl)
            q.append(1.0)
            legs.append({"symbol": sym, "size": _f(p.get("size")), "contract_type": tickers[sym].get("contract_type"),
                         "mark_price": _f(tickers[sym].get("mark_price")),
                         "scenario_pnl_usd": [round(x, 2) for x in pnl]})
        row = {"id": s.get("id"), "name": s.get("name"),
               "type": "Options" if marketplace._has_tag(s, "options") else "Futures" if marketplace._has_tag(s, "futures") else "other",
               "subscribers": subs, "aum_usd": aum, "positions": len(s.get("positions") or []), "legs": legs,
               "not_priced": skipped, "min_copy_usd": _f(sp.get("min_copy_amount")), "max_copy_usd": _f(sp.get("max_copy_amount")),
               "history": hist.get(s.get("id"), {})}
        if cols:
            U = np.array(cols, dtype=float).T                           # scenarios x legs, USD per position
            loss, pnl = supervisor.stress_of(U, np.array(q))
            worst = int(np.argmin(pnl))
            row.update(stress_loss_usd=round(loss, 2), worst_scenario=supervisor.scen_label(scen[worst]).replace("BTC", "underlying"),
                       stress_loss_pct_aum=(loss / aum * 100) if aum else None,
                       loss_per_avg_subscriber_usd=(loss / subs) if subs else None,
                       loss_at_max_copy_usd=(loss / aum * _f(sp.get("max_copy_amount"))) if aum and _f(sp.get("max_copy_amount")) else None)
        rows.append(row)
    ranked = sorted(rows, key=lambda r: (r.get("stress_loss_pct_aum") is None, -(r.get("stress_loss_pct_aum") or 0), r["name"] or ""))
    priced = [r for r in ranked if r.get("stress_loss_pct_aum") is not None]
    return {"ok": True, "source": source, "fetched_unix": fetched_unix, "fetched_utc": marketplace._utc(fetched_unix),
            "stress_set": "underlying -5% and +5%, each with IV +10 pts (Sentinel's admission pair, supervisor.ADMISSION)",
            "strategies": len(rows), "with_positions": sum(1 for r in rows if r["positions"]), "priced": len(priced),
            "total_stress_loss_usd": round(sum(r["stress_loss_usd"] for r in priced), 2),
            "max_stress_loss_pct_aum": max((r["stress_loss_pct_aum"] for r in priced), default=None),
            "history_available": sorted(analytics.keys()) if analytics else [],
            "rows": ranked,
            "notes": [
                "Loss is from current mark under each scenario; unrealised P&L already on the book is not counted.",
                "Futures and perpetuals are linear in the underlying; options are repriced with Black-Scholes at Delta's mark IV.",
                "Per-subscriber figures assume each copy is a pro-rata slice of the strategy's AUM (AUM / subscribers is an average).",
                "Delta's live ROI is % of a 1,000 USD initial capital, summed bucket by bucket; days without a bucket count as 0.",
            ]}


def fetch():
    """Live inputs: strategies, one ticker per held symbol, live analytics per duration. Raises if strategies fail."""
    strategies, url, ts = marketplace.fetch()
    tickers = {}
    for sym in sorted({p.get("product_symbol") for s in strategies for p in s.get("positions") or [] if p.get("product_symbol")}):
        try:
            d = marketplace._get(f"{BASE}/v2/tickers/{sym}")
            if d.get("success") and isinstance(d.get("result"), dict):
                r = d["result"]
                tickers[sym] = {k: r.get(k) for k in ("symbol", "mark_price", "spot_price", "contract_value", "contract_type",
                                                       "strike_price", "mark_vol")} | {"quotes": {"mark_iv": (r.get("quotes") or {}).get("mark_iv")}}
        except Exception:
            pass                                                         # leg is reported as "no ticker"
    analytics = {}
    for dur in DURATIONS:
        try:
            d = marketplace._get(f"{BASE}/v2/strategies/live_analytics?duration={dur}")
            if d.get("success") and isinstance(d.get("result"), list):
                analytics[dur] = [{k: r.get(k) for k in ("strategy_id", "roi", "max_drawdown", "initial_capital", "roi_chart")}
                                  for r in d["result"]]
        except Exception:
            pass                                                         # history shown as unavailable
    return {"source": url, "fetched_unix": ts, "fetched_utc": marketplace._utc(ts),
            "strategies": [marketplace.trim(s) for s in strategies], "tickers": tickers, "analytics": analytics}


def _from(raw):
    return compute(raw["strategies"], raw.get("tickers") or {}, raw.get("analytics") or {}, raw.get("fetched_unix"), raw.get("source"))


def load_snapshot(path=None):
    try:
        d = json.loads(Path(path or SNAPSHOT).read_text())
        return d if isinstance(d.get("strategies"), list) else None
    except (OSError, ValueError, AttributeError):
        return None


def view(now=None, snapshot_path=None):
    now = time.time() if now is None else now
    with _LOCK:
        if _CACHE["val"] is not None and now < _CACHE["until"]:
            return _CACHE["val"]
        try:
            val = dict(_from(fetch()), live=True)
            _CACHE.update(val=val, until=now + TTL_S)
        except Exception as e:
            snap = load_snapshot(snapshot_path)
            if snap:
                val = dict(_from(snap), live=False, live_error=str(e)[:300])
            else:
                val = {"ok": False, "live": False, "error": f"Delta's strategy data is unreachable and no snapshot is saved ({str(e)[:200]})"}
            _CACHE.update(val=val, until=now + RETRY_S)
        return val


if __name__ == "__main__":
    raw = fetch()
    raw["note"] = "Delta India public GETs (no keys): strategies, tickers of held symbols, live_analytics 30d/90d; trimmed."
    SNAPSHOT.write_text(json.dumps(raw, indent=1) + "\n")
    v = _from(raw)
    print(v["fetched_utc"], v["stress_set"], f"priced {v['priced']} of {v['with_positions']} with positions, {v['strategies']} strategies")
    for r in v["rows"]:
        h30, h90 = r["history"].get("30d", {}), r["history"].get("90d", {})
        print(f"{r['name'][:32]:32} {r['type']:7} subs {r['subscribers']:4} aum {r['aum_usd']:>11,.2f}  "
              + (f"loss {r['stress_loss_usd']:>9,.2f} ({r['stress_loss_pct_aum']:.2f}% AUM, {r['worst_scenario']})" if "stress_loss_usd" in r else "no positions open" if not r["positions"] else f"not priced {r['not_priced']}")
              + f"  30d roi {h30.get('roi_pct')} worst7d {h30.get('worst_7d_window_pct')}  90d roi {h90.get('roi_pct')} worst wk {h90.get('worst_week_pct')}")
    print("wrote", SNAPSHOT)
