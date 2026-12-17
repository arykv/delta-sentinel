"""Record Delta Exchange India BTC option quotes (public, read-only API; no keys) every 5 minutes.
Mark prices can be constrained by the risk engine; real fills happen at bid/ask. This builds the record needed to
measure execution cost honestly. One JSON line per snapshot in data/quotes/YYYY-MM-DD.jsonl (UTC date).
    .venv/bin/python record_quotes.py            # runs until stopped
"""
import json, time
from pathlib import Path
import requests

API = "https://api.india.delta.exchange/v2/tickers"
OUT = Path(__file__).parent / "data" / "quotes"
FIELDS = ("best_bid", "best_ask", "bid_iv", "ask_iv", "mark_iv", "bid_size", "ask_size")


def snapshot():
    rows = []
    for ct in ("call_options", "put_options"):
        r = requests.get(API, params={"contract_types": ct, "underlying_asset_symbols": "BTC"}, timeout=30)
        r.raise_for_status()
        for x in r.json().get("result", []):
            q = x.get("quotes") or {}
            rows.append([x["symbol"], x.get("strike_price"), x.get("mark_price"), x.get("spot_price"), x.get("oi"),
                         *[q.get(k) for k in FIELDS], x.get("timestamp")])
    return rows


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    while True:
        t = time.time()
        try:
            rows = snapshot()
            f = OUT / (time.strftime("%Y-%m-%d", time.gmtime(t)) + ".jsonl")
            with f.open("a") as fh:
                fh.write(json.dumps({"t": int(t), "cols": ["symbol", "strike", "mark", "spot", "oi", *FIELDS, "ts_us"],
                                     "rows": rows}) + "\n")
            print(time.strftime("%H:%M:%S"), len(rows), "quotes", flush=True)
        except Exception as e:                      # keep recording through transient errors
            print("error", repr(e), flush=True)
        time.sleep(max(5, 300 - (time.time() - t)))


if __name__ == "__main__":
    main()
