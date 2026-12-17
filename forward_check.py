"""Check the forward test's ledger: did each day's decision and fills happen for all four books? Reads files only.

    .venv/bin/python forward_check.py
Prints one line per decision day and lists missed bars and errors. Exit code 1 if a due decision is missing.
"""
import json
import sys
import time

import forward as fw

BOOKS = fw.BOOKS
utc = lambda t: time.strftime("%d %b %H:%M UTC", time.gmtime(t))


def main():
    rows = [json.loads(x) for x in fw.LEDGER.read_text().splitlines()] if fw.LEDGER.exists() else []
    now = time.time(); bad = False
    print(f"ledger rows: {len(rows)}; runner state file: {'yes' if fw.STATE.exists() else 'no'}")
    d = fw.T0
    while d <= min(now, fw.END):
        dec = [r for r in rows if r.get("event") == "decision" and r["t"] == d]
        missed = any(r.get("event") == "missed_decision" and r["t"] == d for r in rows)
        fills = [r for r in rows if r.get("event") == "fill" and d < r["t"] <= d + 3 * fw.HOUR]
        if missed:
            print(f"{utc(d)}: MISSED (no quotes recorded near the bar)")
        elif dec:
            per = {b: [f"{r['bot'].split()[0]} {r.get('action')} {r.get('size', '')}".strip() for r in dec if r["book"] == b] for b in BOOKS}
            print(f"{utc(d)}: " + " | ".join(f"{b}: {', '.join(v) or 'no request (holding)'}" for b, v in per.items()))
            print(f"   fills within 3 h: {len(fills)} " + ", ".join(f"{r['book']} {r['bot'].split()[0]} {r['size']}" for r in fills))
        elif now - d > 30 * 60:
            print(f"{utc(d)}: NO DECISION LOGGED (is forward.py run alive?)"); bad = True
        else:
            print(f"{utc(d)}: due, not logged yet")
        d += fw.DAY
    errs = [r for r in rows if r.get("event") == "error"]
    if errs:
        print(f"errors: {len(errs)}; last: {utc(errs[-1]['t'])} {errs[-1]['error'][:160]}")
    marks = [r for r in rows if r.get("event") == "mark"]
    if marks:
        m = marks[-1]
        print(f"last mark {utc(m['t'])}: " + ", ".join(f"{b} {m.get(b, 0):+,.2f}" for b in BOOKS))
    if now < fw.T0:
        print(f"first decision at {utc(fw.T0)}, in {(fw.T0 - now) / 3600:.1f} h")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
