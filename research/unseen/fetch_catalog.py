"""Full catalogue of expired BTC options from Delta Exchange India's public API (no key, GET only).

The study's catalogue (data/expired_options.json) starts at expiries on 16 Sep 2026 because the first fetch stopped
at 10,000 rows. The API pages further back. This pages to the end and keeps every BTC call/put with its raw-page
SHA-256, so the untouched pre-study period can be replayed exactly like the study. Writes:
    research/unseen/expired_btc_options_full.json
    research/unseen/raw/catalog_page_NNNN.json   (raw responses, with fetch time and SHA-256)
"""
import hashlib
import json
import time
from pathlib import Path

import requests

API = "https://api.india.delta.exchange/v2"
HERE = Path(__file__).parent
RAW = HERE / "raw"
RAW.mkdir(parents=True, exist_ok=True)
KEEP = ("symbol", "strike_price", "settlement_time", "contract_value", "contract_type", "launch_time")


def main():
    after, page, btc = None, 0, []
    while True:
        p = dict(contract_types="call_options,put_options", states="expired", page_size=1000)
        if after:
            p["after"] = after
        for attempt in range(5):
            try:
                resp = requests.get(API + "/products", params=p, timeout=60); resp.raise_for_status(); break
            except Exception:
                time.sleep(5 * (attempt + 1))
        else:
            raise SystemExit(f"page {page}: failed 5 times")
        body = resp.json()
        (RAW / f"catalog_page_{page:04d}.json").write_text(json.dumps(
            {"query": ["/products", p], "fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "sha256": hashlib.sha256(resp.content).hexdigest(), "body": body}))
        res = body.get("result") or []
        btc += [{k: x.get(k) for k in KEEP} for x in res if x["symbol"].split("-")[1] == "BTC"]
        after = (body.get("meta") or {}).get("after")
        page += 1
        if page % 10 == 0:
            print(page, len(btc), min(x["settlement_time"] for x in btc), flush=True)
        if not res or not after:
            break
        time.sleep(0.2)
    btc.sort(key=lambda x: (x["settlement_time"], x["symbol"]))
    (HERE / "expired_btc_options_full.json").write_text(json.dumps(btc))
    print("done", page, "pages", len(btc), "BTC options", btc[0]["settlement_time"], "->", btc[-1]["settlement_time"])


if __name__ == "__main__":
    main()
