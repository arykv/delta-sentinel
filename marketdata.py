"""Frozen Delta Exchange India market data: fetch once, store raw responses with SHA-256, replay offline.

All prices are Delta's own: MARK:BTCUSD (underlying mark) and MARK:<option symbol> hourly candles.
Candle `time` is the bar OPEN time (UTC); we use the bar close (= time + 3600) as the decision instant.
"""
import hashlib
import json
import time
from pathlib import Path

import requests

API = "https://api.india.delta.exchange/v2"
HERE = Path(__file__).parent
RAW = HERE / "data" / "raw"
try:
    RAW.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


def _get(path, params):
    key = hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
    f = RAW / f"{key}.json"
    if f.exists():
        return json.loads(f.read_text())
    r = requests.get(API + path, params=params, timeout=30)
    r.raise_for_status()
    body = r.json()
    rec = {"query": [path, params], "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "sha256": hashlib.sha256(r.content).hexdigest(), "body": body}
    try:
        f.write_text(json.dumps(rec))
    except OSError:                                    # read-only host: serve the response without caching it
        return json.loads(json.dumps(rec))
    return json.loads(f.read_text())


def candles(symbol, start, end, resolution="1h"):
    """{bar_close_unix: close} for [start, end]. Delta caps rows per call, so page by 2000 bars."""
    out, s = {}, start
    while s < end:
        e = min(end, s + 2000 * 3600)
        rows = _get("/history/candles", {"resolution": resolution, "symbol": symbol, "start": s, "end": e})["body"].get("result") or []
        for r in rows:
            out[int(r["time"]) + 3600] = float(r["close"])
        s = e
    return dict(sorted(out.items()))


def expired_btc_options():
    f = HERE / "data" / "expired_options.json"
    return json.loads(f.read_text())


def manifest():
    """Checksums of every frozen raw response, for the evidence panel."""
    return [{"file": p.name, "query": json.loads(p.read_text())["query"], "sha256": json.loads(p.read_text())["sha256"]}
            for p in sorted(RAW.glob("*.json"))]


def forget(path, params):
    """Drop one cached response, so a request made before the data existed is fetched again (live use only)."""
    key = hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
    (RAW / f"{key}.json").unlink(missing_ok=True)
