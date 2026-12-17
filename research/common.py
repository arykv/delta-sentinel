"""Shared helpers for isolated research code. Importing this module redirects NEW Delta API responses to
research/cache/raw/ (read-through from the frozen data/raw/ first), so research runs never add files to the
study's frozen evidence cache. Responses are stored exactly as marketdata.py stores them (query, fetch time, SHA-256).
"""
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import marketdata  # noqa: E402
import requests  # noqa: E402

CACHE = ROOT / "research" / "cache" / "raw"
CACHE.mkdir(parents=True, exist_ok=True)
# The audit's fixed data end: 15 Dec 2026 20:07 UTC (the last BTC page the study itself cached). Using a fixed end keeps every run reproducible.
DATA_END = 1797365269


def _get(path, params):
    key = hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
    for d in (marketdata.RAW, CACHE):
        f = d / f"{key}.json"
        if f.exists():
            return json.loads(f.read_text())
    for attempt in range(4):
        try:
            r = requests.get(marketdata.API + path, params=params, timeout=30)
            r.raise_for_status()
            break
        except Exception:
            if attempt == 3:
                raise
            time.sleep(3 * (attempt + 1))
    f = CACHE / f"{key}.json"
    f.write_text(json.dumps({"query": [path, params], "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                             "sha256": hashlib.sha256(r.content).hexdigest(), "body": r.json()}))
    return json.loads(f.read_text())


marketdata._get = _get


def utc(t, fmt="%d %b %H:%M"):
    return time.strftime(fmt, time.gmtime(t))
