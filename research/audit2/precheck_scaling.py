"""Does the pre-trade check scale with worker processes? Measured on the team laptop, with whatever else it is running.

    .venv/bin/python research/audit2/precheck_scaling.py      # writes research/audit2/out/precheck_scaling.json

research/audit2/precheck_load.py measured ONE server process: about 80 checks/s with one client and 78/s with four
clients at once, so more clients did not add throughput. That is expected for one CPython process (the GIL lets one
thread run Python at a time). This script tests the claim that throughput grows with worker PROCESSES:

(a) In-process: W = 1, 2, 4, 8 worker processes (multiprocessing, spawn), each calling precheck.precheck() in a loop
    for DURATION_S seconds after a common barrier. Reports total checks/s, per-call wall p50/p95 and per-call CPU p50
    (if wall time per call grows while CPU time per call does not, the workers are waiting for a core).
(b) Over HTTP: K = 1, 2, 4 copies of server.py (PORT 8860+, each with its own temp state dir and ledger), driven by
    4*K client processes (one sequential request loop each) that send requests round-robin across the copies.
    Reports checks/s, p50, p95 and errors.

Every request carries a unique signal_id, so the idempotency store never replays a stored answer (replays counted and
reported; expected 0). Each process's store holds at most 10,000 ids; runs are short enough to stay far below that.
Request body: every book in data/supervisor_presets.json with a pending order (the same set precheck_load.py uses:
today that is one book, 27 Oct 2026 12:00 UTC, budget $3,000, answer REDUCE to 0.931 BTC).
Each configuration runs ROUNDS times (ascending, then descending order) so drift in the laptop's other load shows up.
No request leaves 127.0.0.1; nothing is sent to Delta.
"""
import json
import multiprocessing as mp
import os
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("SCALING_OUT") or ROOT / "research/audit2/out/precheck_scaling.json")   # override: smoke tests
PY = sys.executable
DURATION_S = float(os.environ.get("SCALING_DURATION_S") or 10.0)
ROUNDS = int(os.environ.get("SCALING_ROUNDS") or 2)
WORKERS = [1, 2, 4, 8]
SERVERS = [1, 2, 4]
CLIENTS_PER_SERVER = 4
BASE_PORT = 8860                                      # this script may only use ports 8860-8869

TMP = tempfile.mkdtemp(prefix="sentinel-scaling-")
SAFE_ENV = {"SENTINEL_STATE_DIR": TMP, "SENTINEL_DB": os.path.join(TMP, "ledger.sqlite"),
            "SENTINEL_TESTNET_ENV_FILE": os.path.join(TMP, "none.env"),
            "SENTINEL_GOOGLE_ENV_FILE": os.path.join(TMP, "none.env")}
os.environ.update(SAFE_ENV)
for _k in ("DELTA_TESTNET_API_KEY", "DELTA_TESTNET_API_SECRET", "SENTINEL_HOSTED"):
    os.environ.pop(_k, None)


def bodies():
    out = []
    for p in json.loads((ROOT / "data/supervisor_presets.json").read_text()):
        if p.get("order"):
            out.append({"positions": p["positions"], "S0": p["S0"], "t0": p["t0"], "budget": 3000, "order": p["order"]})
    return out


def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 2) if xs else None


def lat_summary(xs):
    return {"n": len(xs), "p50_ms": pct(xs, .5), "p95_ms": pct(xs, .95), "p99_ms": pct(xs, .99),
            "mean_ms": round(statistics.mean(xs), 2) if xs else None}


# ---------------------------------------------------------------- (a) in-process workers
def inproc_worker(idx, tag, books, barrier, q, dur):
    sys.path.insert(0, str(ROOT))
    import precheck
    for i in range(5):                                             # warm-up: imports, caches; not counted
        precheck.precheck(dict(books[i % len(books)], signal_id=f"warm-{tag}-{idx}-{i}"))
    barrier.wait()
    start = time.time(); end = start + dur
    lat, cpu, dec, replayed, n = [], [], {}, 0, 0
    while True:
        c = time.process_time(); t = time.perf_counter()
        r = precheck.precheck(dict(books[n % len(books)], signal_id=f"{tag}-{idx}-{n}"))
        lat.append((time.perf_counter() - t) * 1000); cpu.append((time.process_time() - c) * 1000)
        dec[r["decision"]] = dec.get(r["decision"], 0) + 1
        replayed += bool(r.get("replayed")); n += 1
        if time.time() >= end:
            break
    q.put({"idx": idx, "start": start, "end": time.time(), "lat": lat, "cpu": cpu, "dec": dec, "replayed": replayed,
           "store_size": len(precheck._SEEN)})


def run_inproc(w, tag, books):
    ctx = mp.get_context("spawn")
    barrier, q = ctx.Barrier(w + 1), ctx.Queue()
    la0 = os.getloadavg()
    ps = [ctx.Process(target=inproc_worker, args=(i, tag, books, barrier, q, DURATION_S)) for i in range(w)]
    for p in ps:
        p.start()
    barrier.wait(timeout=180)
    res = [q.get(timeout=DURATION_S + 120) for _ in ps]
    for p in ps:
        p.join(timeout=30)
    wall = max(r["end"] for r in res) - min(r["start"] for r in res)
    lat = [x for r in res for x in r["lat"]]; cpu = [x for r in res for x in r["cpu"]]
    dec = {}
    for r in res:
        for k, v in r["dec"].items():
            dec[k] = dec.get(k, 0) + v
    return {"workers": w, "checks": len(lat), "wall_s": round(wall, 2), "checks_per_s": round(len(lat) / wall, 1),
            "per_worker_checks_per_s": [round(len(r["lat"]) / (r["end"] - r["start"]), 1) for r in sorted(res, key=lambda r: r["idx"])],
            "wall_per_call": lat_summary(lat), "cpu_per_call": lat_summary(cpu),
            "decisions": dec, "replayed": sum(r["replayed"] for r in res),
            "max_store_size": max(r["store_size"] for r in res), "loadavg_before": [round(x, 2) for x in la0],
            "loadavg_after": [round(x, 2) for x in os.getloadavg()]}


# ---------------------------------------------------------------- (b) HTTP: K server copies, 4K client processes
def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start_servers(k, tag):
    procs = []
    for j in range(k):
        port = BASE_PORT + j
        if port_open(port):
            raise SystemExit(f"port {port} is already in use; not touching it")
        d = os.path.join(TMP, f"{tag}-srv{j}"); os.makedirs(d, exist_ok=True)
        env = dict(os.environ, PORT=str(port), SENTINEL_STATE_DIR=d, SENTINEL_DB=os.path.join(d, "ledger.sqlite"))
        log = open(os.path.join(d, "server.log"), "w")
        procs.append((subprocess.Popen([PY, "server.py"], cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT),
                      port, log))
    t = time.time()
    for _, port, _ in procs:
        while not port_open(port):
            if time.time() - t > 60:
                stop_servers(procs)
                raise SystemExit(f"server on {port} did not start; see {TMP}")
            time.sleep(0.1)
    return procs


def stop_servers(procs):
    for p, _, log in procs:                               # only the processes this script started
        p.terminate()
    for p, _, log in procs:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill(); p.wait()
        log.close()


def post(port, body, timeout=30):
    from urllib.request import Request, urlopen
    req = Request(f"http://127.0.0.1:{port}/api/v1/precheck", data=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def http_client(idx, tag, ports, books, barrier, q, dur):
    from urllib.error import HTTPError
    for i in range(2):                                             # warm-up: not counted
        post(ports[(idx + i) % len(ports)], dict(books[0], signal_id=f"warm-{tag}-{idx}-{i}"))
    barrier.wait()
    start = time.time(); end = start + dur
    lat, comp, dec, err, replayed, n = [], [], {}, {}, 0, 0
    while True:
        port = ports[(idx + n) % len(ports)]                       # round-robin across the copies
        t = time.perf_counter()
        try:
            d = post(port, dict(books[n % len(books)], signal_id=f"{tag}-{idx}-{n}"))
            lat.append((time.perf_counter() - t) * 1000); comp.append(d.get("compute_ms") or 0.0)
            dec[d["decision"]] = dec.get(d["decision"], 0) + 1; replayed += bool(d.get("replayed"))
        except HTTPError as e:
            err[f"HTTP {e.code}"] = err.get(f"HTTP {e.code}", 0) + 1
        except Exception as e:                                     # timeouts, refused connections
            err[type(e).__name__] = err.get(type(e).__name__, 0) + 1
        n += 1
        if time.time() >= end:
            break
    q.put({"idx": idx, "start": start, "end": time.time(), "lat": lat, "comp": comp, "dec": dec, "err": err,
           "replayed": replayed, "sent": n})


def run_http(k, tag, books):
    procs = start_servers(k, tag)
    try:
        ports = [p for _, p, _ in procs]
        for port in ports:                                         # first call per server pays the imports
            for i in range(5):
                post(port, dict(books[0], signal_id=f"srvwarm-{tag}-{port}-{i}"), timeout=120)
        c = CLIENTS_PER_SERVER * k
        ctx = mp.get_context("spawn")
        barrier, q = ctx.Barrier(c + 1), ctx.Queue()
        la0 = os.getloadavg()
        cs = [ctx.Process(target=http_client, args=(i, tag, ports, books, barrier, q, DURATION_S)) for i in range(c)]
        for p in cs:
            p.start()
        barrier.wait(timeout=180)
        res = [q.get(timeout=DURATION_S + 120) for _ in cs]
        for p in cs:
            p.join(timeout=30)
    finally:
        stop_servers(procs)
    wall = max(r["end"] for r in res) - min(r["start"] for r in res)
    lat = [x for r in res for x in r["lat"]]; comp = [x for r in res for x in r["comp"]]
    dec, err = {}, {}
    for r in res:
        for k2, v in r["dec"].items():
            dec[k2] = dec.get(k2, 0) + v
        for k2, v in r["err"].items():
            err[k2] = err.get(k2, 0) + v
    return {"servers": k, "clients": c, "ports": ports, "requests_sent": sum(r["sent"] for r in res),
            "checks_ok": len(lat), "errors": sum(err.values()), "error_kinds": err, "wall_s": round(wall, 2),
            "checks_per_s": round(len(lat) / wall, 1), "round_trip": lat_summary(lat),
            "server_compute_ms": lat_summary(comp), "decisions": dec, "replayed": sum(r["replayed"] for r in res),
            "loadavg_before": [round(x, 2) for x in la0], "loadavg_after": [round(x, 2) for x in os.getloadavg()]}


# ---------------------------------------------------------------- machine context
def sysctl(name):
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5).stdout.strip() or None
    except Exception:
        return None


def busy_processes():
    """CPU already in use when the run starts (ps %CPU, summed), plus the five busiest executables (basename only)."""
    try:
        rows = subprocess.run(["ps", "-axo", "pcpu=,comm="], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    procs = []
    for line in rows.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            try:
                procs.append((float(parts[0]), os.path.basename(parts[1])))
            except ValueError:
                pass
    procs.sort(reverse=True)
    return {"cpu_pct_sum_all_processes": round(sum(p[0] for p in procs), 1),
            "top5": [{"cpu_pct": p[0], "name": p[1]} for p in procs[:5]]}


def jobs_running():
    try:
        rows = subprocess.run(["ps", "-axwwo", "command="], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    return {"record_quotes.py": "record_quotes.py" in rows, "forward.py run": "forward.py run" in rows,
            "other server.py processes": sum(1 for l in rows.splitlines() if l.rstrip().endswith("server.py")
                                              and "disclaimer" not in l)}


def main():
    t_run = time.time()
    books = bodies()
    machine = {"cpu": sysctl("machdep.cpu.brand_string"), "hw.ncpu": sysctl("hw.ncpu"),
               "hw.perflevel0.name": sysctl("hw.perflevel0.name"),
               "hw.perflevel0.physicalcpu": sysctl("hw.perflevel0.physicalcpu"),
               "hw.perflevel1.name": sysctl("hw.perflevel1.name"),
               "hw.perflevel1.physicalcpu": sysctl("hw.perflevel1.physicalcpu"),
               "os": f"{platform.system()} {platform.release()} {platform.machine()}",
               "python": platform.python_version(), "loadavg_at_start": [round(x, 2) for x in os.getloadavg()],
               "busy_at_start": busy_processes(), "jobs_running_at_start": jobs_running()}
    print(json.dumps(machine, indent=1), flush=True)
    inproc, http = [], []
    for rnd in range(ROUNDS):
        order = WORKERS if rnd % 2 == 0 else WORKERS[::-1]
        for w in order:
            r = run_inproc(w, f"r{rnd}w{w}", books); r["round"] = rnd + 1; inproc.append(r)
            print(f"in-process round {rnd + 1} W={w}: {r['checks_per_s']}/s  p50 {r['wall_per_call']['p50_ms']} ms  "
                  f"p95 {r['wall_per_call']['p95_ms']} ms  cpu p50 {r['cpu_per_call']['p50_ms']} ms  "
                  f"load {r['loadavg_before'][0]}", flush=True)
        order = SERVERS if rnd % 2 == 0 else SERVERS[::-1]
        for k in order:
            r = run_http(k, f"r{rnd}k{k}", books); r["round"] = rnd + 1; http.append(r)
            print(f"HTTP round {rnd + 1} K={k} C={r['clients']}: {r['checks_per_s']}/s  p50 {r['round_trip']['p50_ms']} ms  "
                  f"p95 {r['round_trip']['p95_ms']} ms  errors {r['errors']}  load {r['loadavg_before'][0]}", flush=True)

    def by(rows, key):
        out = {}
        for v in sorted({r[key] for r in rows}):
            xs = [r["checks_per_s"] for r in rows if r[key] == v]
            out[str(v)] = {"checks_per_s_each_round": xs, "checks_per_s_mean": round(statistics.mean(xs), 1)}
        return out

    out = {"generated_utc": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(t_run)),
           "run_seconds": round(time.time() - t_run, 1),
           "script": "research/audit2/precheck_scaling.py",
           "machine": machine,
           "setup": {"duration_s_per_run": DURATION_S, "rounds": ROUNDS, "workers": WORKERS, "servers": SERVERS,
                     "clients_per_server": CLIENTS_PER_SERVER, "books": len(books),
                     "body": "every preset in data/supervisor_presets.json with a pending order, budget 3000, a unique "
                             "signal_id per request (so no stored answer is replayed)",
                     "http": "K copies of server.py (stdlib ThreadingHTTPServer) on ports 8860+, each its own temp "
                             "state dir; 4*K client processes, one sequential request loop each, round-robin across "
                             "the copies; localhost round trip measured at the client"},
           "note": "Measured on the team laptop while other jobs were running (machine.jobs_running_at_start: the Sentinel quote recorder, the forward test, other Sentinel servers; machine.busy_at_start: CPU already in use). These numbers are what this busy laptop did, not what a dedicated server would do.",
           "in_process": inproc, "http": http,
           "summary": {"in_process_checks_per_s_by_workers": by(inproc, "workers"),
                       "http_checks_per_s_by_servers": by(http, "servers")}}
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out["summary"], indent=1))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
