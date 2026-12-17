"""Measured latency of POST /api/v1/precheck on this laptop (one Python process, the project's own server class).

    .venv/bin/python research/audit2/precheck_load.py      # writes research/audit2/out/precheck_load.json

Books: the three historical books in data/supervisor_presets.json (each with a pending order). Phase 1: 300 requests
one after another. Phase 2: 4 clients at once, 100 requests each. Latency is measured at the client (HTTP round trip
on localhost), so it includes JSON parsing and the HTTP stack, not network distance to an exchange.
"""
import json
import os
import platform
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="sentinel-load-")
os.environ["SENTINEL_STATE_DIR"], os.environ["SENTINEL_DB"] = TMP, os.path.join(TMP, "ledger.sqlite")
os.environ["SENTINEL_TESTNET_ENV_FILE"] = os.path.join(TMP, "none.env")
os.environ["SENTINEL_GOOGLE_ENV_FILE"] = os.path.join(TMP, "none.env")
os.environ.pop("DELTA_TESTNET_API_KEY", None); os.environ.pop("DELTA_TESTNET_API_SECRET", None)
import server  # noqa: E402

# The market-health layer reads the server's hourly cache. Fill it from a fixed unlocked reading (no network, nothing
# written to data/raw), so these numbers are the per-call path; the once-per-bar computation is not in them.
server.PC_HEALTH_SOURCE = lambda hour: {"health": 90.0, "driver": "fixed reading for the load test", "watch": 0,
                                        "locked": False, "lock_rule": "load test: not a market reading", "bar": hour}
server.PC_HEALTH["entry"] = None

BOOKS = []
for p in json.loads((ROOT / "data/supervisor_presets.json").read_text()):
    if p.get("order"):
        BOOKS.append({"positions": p["positions"], "S0": p["S0"], "t0": p["t0"], "budget": 3000, "order": p["order"]})


def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1)


def summary(lat, wall):
    return {"n": len(lat), "p50_ms": pct(lat, .5), "p95_ms": pct(lat, .95), "p99_ms": pct(lat, .99),
            "max_ms": round(max(lat), 1), "mean_ms": round(statistics.mean(lat), 1),
            "throughput_per_s": round(len(lat) / wall, 1)}


def main():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/api/v1/precheck"
    decisions = {}

    def one(i):
        b = json.dumps(BOOKS[i % len(BOOKS)]).encode()
        t = time.perf_counter()
        with urlopen(Request(url, data=b, headers={"Content-Type": "application/json"}, method="POST"), timeout=30) as r:
            d = json.loads(r.read())
        ms = (time.perf_counter() - t) * 1000
        decisions[d["decision"]] = decisions.get(d["decision"], 0) + 1
        return ms, d["compute_ms"]

    for i in range(10):
        one(i)                                         # warm-up, not counted
    decisions.clear()
    t = time.perf_counter(); seq = [one(i) for i in range(300)]; w1 = time.perf_counter() - t
    t = time.perf_counter()
    with ThreadPoolExecutor(4) as ex:
        par = list(ex.map(one, range(400)))
    w2 = time.perf_counter() - t
    httpd.shutdown()
    out = {"generated_utc": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
           "machine": f"{platform.machine()} {platform.system()} {platform.release()}, Python {platform.python_version()}, one process",
           "books": len(BOOKS), "decisions_seen": decisions,
           "sequential_round_trip": summary([x[0] for x in seq], w1),
           "sequential_compute_only": summary([x[1] for x in seq], w1),
           "four_clients_round_trip": summary([x[0] for x in par], w2),
           "note": "Localhost round trips on a laptop, Python's built-in HTTP server: the budget rule and the market-health "
                   "lock read from the server's hourly cache (filled once from a fixed unlocked reading, no network; the "
                   "once-per-bar health computation is not in these numbers), no AI check. A production service would run "
                   "several workers; this is a floor for what one process does."}
    (ROOT / "research/audit2/out/precheck_load.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
