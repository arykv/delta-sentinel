"""Fetch (once, cached) the hourly marks of every option the bots would choose at 12:00 UTC on every day of the
untouched span. Selection depends only on the time, the BTC mark and the catalogue (never on outcomes), so the same
set serves every policy. Logs days with no listing or no mark.
    .venv/bin/python research/unseen/prefetch.py START END    (YYYY-MM-DD)
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common  # noqa: E402

import study  # noqa: E402
from replay2 import BOTS  # noqa: E402
from audit.engine import _choose  # noqa: E402
from unseen.market import UnseenMarket  # noqa: E402

HERE = Path(__file__).parent


def main(start, end):
    t_start, t_end = study.ts(start), study.ts(end)
    mk = UnseenMarket(t_start - 200 * 86400, common.DATA_END, settle_from=t_start, settle_to=t_end + 70 * 86400)
    days = list(range(t_start + 12 * 3600, t_end, 86400))
    need, log = set(), []
    for t in days:
        if t not in mk.und:
            log.append({"t": t, "issue": "no BTC mark"}); continue
        for b in BOTS:
            o = _choose(mk, b, t, mk.und[t])
            if o is None:
                log.append({"t": t, "bot": b["name"], "issue": "no listing"}); continue
            need |= {o["C"][1], o["P"][1]}
    print(len(days), "days;", len(need), "option symbols to fetch;", len(log), "issues", flush=True)
    t0 = time.time()

    def get(sym):
        try:
            return sym, len(mk.mark(sym))
        except Exception as e:
            return sym, f"error {type(e).__name__}: {e}"
    res = {}
    with ThreadPoolExecutor(3) as ex:
        for i, (sym, n) in enumerate(ex.map(get, sorted(need))):
            res[sym] = n
            if i % 200 == 0:
                print(i, sym, n, f"{time.time() - t0:.0f}s", flush=True)
    empty = [s for s, n in res.items() if n == 0 or isinstance(n, str)]
    (HERE / f"prefetch_{start}_{end}.json").write_text(json.dumps({"days": len(days), "symbols": len(need), "issues": log,
                                                                     "empty_or_error": empty}, indent=1))
    print("done", len(res), "fetched;", len(empty), "empty/error", flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
