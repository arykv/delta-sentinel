"""Delta's Algo Marketplace today, read from Delta India's public strategy list (GET only, no keys, no account).

Source: GET https://cdn.india.deltaex.org/v2/strategies (same JSON at https://api.india.delta.exchange/v2/strategies).
Each strategy carries its tags ("Options" / "Futures"), stats {subscribers, pnl, aum}, specs (settling asset, legs,
leverage) and the strategy's own open positions. This module reports only what those fields support:
- live strategies, subscriptions and capital (sum of Delta's "aum" field, USD-settled strategies only);
- options vs futures strategies (from Delta's tags);
- strategies per underlying (read from the strategy name: the list has no underlying field);
- contracts that two or more strategies hold on the same side right now (from Delta's positions field).
Subscriptions are summed per strategy: Delta's public list has no per-trader view, so a trader in two strategies
counts twice, and nothing public says how many traders copy more than one.

The server keeps the last answer for 15 minutes. If Delta does not answer, it serves the saved snapshot
(data/marketplace_snapshot.json) with that snapshot's fetch time.

    .venv/bin/python marketplace.py            # fetch once and write data/marketplace_snapshot.json
"""
import json
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).parent
SNAPSHOT = HERE / "data" / "marketplace_snapshot.json"
URLS = ("https://cdn.india.deltaex.org/v2/strategies", "https://api.india.delta.exchange/v2/strategies")
TIMEOUT_S = 5
TTL_S = 15 * 60
RETRY_S = 60                      # after a failed live fetch, serve the snapshot for this long before trying again
USD_ASSET_ID = 14                 # Delta India GET /v2/assets: id 14 is USD (checked 17 Dec 2026)
UNDERLYINGS = ("BTC", "ETH", "SOL", "XRP")
_LOCK = threading.Lock()
_CACHE = {"val": None, "until": 0.0}


def _get(url, timeout=TIMEOUT_S):
    import requests                                         # certifi's CA bundle (the stdlib may lack one on macOS)
    r = requests.get(url, timeout=timeout, headers={"accept": "application/json"})   # fixed public URL, GET only
    r.raise_for_status()
    return r.json()


def fetch():
    """Live strategy list from Delta's public API. Returns (strategies, source_url, fetched_unix). Raises if none answer."""
    errs = []
    for url in URLS:
        try:
            d = _get(url)
            if isinstance(d, dict) and d.get("success") and isinstance(d.get("result"), list):
                return d["result"], url, time.time()
            errs.append(f"{url}: unexpected reply")
        except Exception as e:                              # network, HTTP or JSON error: try the next URL
            errs.append(f"{url}: {type(e).__name__}: {e}")
    raise RuntimeError("; ".join(errs))


def trim(s):
    """Keep only the fields this module reads (drops backtest charts and descriptions)."""
    sp = s.get("specs") or {}
    return {"id": s.get("id"), "name": s.get("name"), "tags": s.get("tags") or [], "stats": s.get("stats") or {},
            "specs": {k: sp[k] for k in ("launch_date", "settling_asset_id", "no_of_legs", "max_subscribed_users",
                                         "leg_keys", "is_private?") if k in sp}
                     | {k: sp[k] for k in sp.get("leg_keys") or [] if k in sp},
            "positions": [{k: p.get(k) for k in ("product_symbol", "size", "entry_price", "margin_mode", "updated_at")}
                          for p in s.get("positions") or []]}


def _dec(x):
    try:
        return Decimal(str(x))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _has_tag(s, tag):
    return any(str(t).strip().lower() == tag for t in s.get("tags") or [])


def underlying(name):
    """BTC/ETH/SOL/XRP when the strategy name says so (Delta's list has no underlying field); else 'other'."""
    words = str(name or "").upper().replace("-", " ").split()
    return next((u for u in UNDERLYINGS if u in words), "other")


def _utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def summarise(strategies, fetched_unix=None, source=None):
    """Numbers the strategy list supports, nothing more. Money is in USD, kept to the cent as Delta sends it."""
    rows = [s for s in strategies if isinstance(s, dict)]
    subs = sum(int((s.get("stats") or {}).get("subscribers") or 0) for s in rows)
    usd = [s for s in rows if (s.get("specs") or {}).get("settling_asset_id") == USD_ASSET_ID]
    aums = [_dec((s.get("stats") or {}).get("aum")) for s in usd]
    aum = sum((a for a in aums if a is not None), Decimal(0))

    def group(sel):
        g = [s for s in rows if sel(s)]
        a = sum((_dec((s.get("stats") or {}).get("aum")) or Decimal(0) for s in g
                 if (s.get("specs") or {}).get("settling_asset_id") == USD_ASSET_ID), Decimal(0))
        return {"strategies": len(g), "subscriptions": sum(int((s.get("stats") or {}).get("subscribers") or 0) for s in g),
                "aum_usd": float(a), "names": [s.get("name") for s in g]}

    by_under = {}
    for s in rows:
        by_under.setdefault(underlying(s.get("name")), []).append(s)
    held = {}
    for s in rows:
        for p in s.get("positions") or []:
            size = _dec(p.get("size"))
            if not p.get("product_symbol") or not size:
                continue
            side = "short" if size < 0 else "long"
            held.setdefault((p["product_symbol"], side), []).append({"strategy": s.get("name"), "size": int(size)})
    shared = [{"product_symbol": sym, "side": side, "strategies": v}
              for (sym, side), v in sorted(held.items()) if len({x["strategy"] for x in v}) >= 2]
    return {
        "ok": True,
        "source": source,
        "fetched_unix": fetched_unix,
        "fetched_utc": _utc(fetched_unix),
        "strategies": len(rows),
        "subscriptions": subs,
        "aum_usd": float(aum),
        "aum_strategies": len([a for a in aums if a is not None]),
        "aum_not_usd_settled": len(rows) - len(usd),
        "options": group(lambda s: _has_tag(s, "options")),
        "futures": group(lambda s: _has_tag(s, "futures")),
        "by_underlying": {u: len(v) for u, v in sorted(by_under.items())},
        "btc": group(lambda s: underlying(s.get("name")) == "BTC"),
        "btc_options": group(lambda s: underlying(s.get("name")) == "BTC" and _has_tag(s, "options")),
        "with_open_positions": sum(1 for s in rows if s.get("positions")),
        "same_contract_same_side": shared,
        "notes": [
            "Subscriptions are summed per strategy: a trader in two strategies counts twice. Delta's public list "
            "has no per-trader view, so how many traders copy more than one strategy is not known from it.",
            "Capital is the sum of Delta's 'aum' field over USD-settled strategies.",
            "Options/futures come from Delta's tags; the underlying is read from the strategy name.",
            "Open positions are each strategy's own, as Delta's list reports them at fetch time.",
        ],
    }


def load_snapshot(path=None):
    f = Path(path or SNAPSHOT)
    try:
        d = json.loads(f.read_text())
        return d if isinstance(d.get("result"), list) else None
    except (OSError, ValueError, AttributeError):
        return None


def view(now=None, snapshot_path=None):
    """Live summary (cached 15 min); if Delta is unreachable, the saved snapshot, labelled with its own fetch time."""
    now = time.time() if now is None else now
    with _LOCK:
        if _CACHE["val"] is not None and now < _CACHE["until"]:
            return _CACHE["val"]
        try:
            rows, url, ts = fetch()
            val = dict(summarise(rows, ts, url), live=True)
            _CACHE.update(val=val, until=now + TTL_S)
        except Exception as e:
            snap = load_snapshot(snapshot_path)
            if snap:
                val = dict(summarise(snap["result"], snap.get("fetched_unix"), snap.get("source")), live=False,
                           live_error=str(e)[:300])
            else:
                val = {"ok": False, "live": False, "error": f"Delta's strategy list is unreachable and no snapshot is saved ({str(e)[:200]})"}
            _CACHE.update(val=val, until=now + RETRY_S)
        return val


def save_snapshot(path=None):
    rows, url, ts = fetch()
    out = {"source": url, "fetched_unix": ts, "fetched_utc": _utc(ts),
           "note": "Delta India public strategy list, trimmed to the fields marketplace.py reads (GET, no keys).",
           "result": [trim(s) for s in rows]}
    Path(path or SNAPSHOT).write_text(json.dumps(out, indent=1) + "\n")
    return out


if __name__ == "__main__":
    o = save_snapshot()
    s = summarise(o["result"], o["fetched_unix"], o["source"])
    print(json.dumps({k: s[k] for k in ("source", "fetched_utc", "strategies", "subscriptions", "aum_usd", "options", "futures",
                                         "by_underlying", "btc", "btc_options", "same_contract_same_side")}, indent=1))
    print("wrote", SNAPSHOT)
