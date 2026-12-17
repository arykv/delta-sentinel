"""Sentinel pre-order gate for webhook-driven perpetual orders (paper mode; no exchange writes).

Flow for every alert: durable unique event record -> reconcile position + working orders -> freshness check ->
split into reduce-only (exit) and opening parts -> policy check on the opening part -> decision receipt.
Exits that verifiably reduce a position are never blocked. Opening risk is blocked when the feed is stale, the
account is locked (market health critical), or the projected stress loss would exceed the trader's budget.

Idempotency: the same alert id + same payload returns the original receipt (no second order). The same id with a
different payload is rejected. Decisions are serialized per account (one SQLite transaction each).

Strategy-aware alerts (optional). A TradingView strategy alert can carry the strategy's own view of its position:
strategy, prev_market_position(+_size), market_position(+_size), and an optional increasing seq. With these Sentinel
keeps three states apart: market health (the lock), the account's confirmed position, and the position the strategy
believes it holds. When the strategy and the account disagree, the strategy is marked "needs review": exits that move
the account toward the strategy's target still pass, but no fresh risk is opened for that account until the trader
reconciles (resync). Clearing the market lock does not reconcile a strategy, and reconciling does not clear the lock.
Plain alerts (side + qty only) carry no intent: while a strategy needs review, their opening part is held.
Scope: one paper account, one instrument (BTCUSD perpetual), integer lots, one strategy owning the account position.
Paper fills of allowed parts are assumed immediate here; execution.py tests partial fills and lost acknowledgements.
"""
import hashlib
import re
import json
import sqlite3
import time
from pathlib import Path

DB = Path(__file__).parent / "data" / "ledger.sqlite"
FRESH_S = 5.0          # live underlying / order-state freshness limit
ID_RE = r"[A-Za-z0-9_.:-]{1,64}"
DIRS = {"long": 1, "short": -1, "flat": 0}


def connect(path=DB):
    con = sqlite3.connect(path, isolation_level=None, check_same_thread=False)   # callers serialize with a lock
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, received REAL NOT NULL,
                                      payload TEXT NOT NULL, receipt TEXT);
    CREATE TABLE IF NOT EXISTS state(account TEXT PRIMARY KEY, position INTEGER NOT NULL, working INTEGER NOT NULL,
                                     locked INTEGER NOT NULL, budget REAL NOT NULL, loss_per_lot REAL NOT NULL,
                                     feed_ts REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS strategy(account TEXT NOT NULL, name TEXT NOT NULL, believed INTEGER NOT NULL,
                                        last_seq INTEGER, needs_review INTEGER NOT NULL, PRIMARY KEY(account, name));
    """)
    return con


def reset(con, position=3, budget=600.0, loss_per_lot=100.0):
    """Demo account: long `position` lots of BTCUSD perpetual; stress loss per lot under the -5% scenario."""
    con.execute("DELETE FROM events"); con.execute("DELETE FROM state"); con.execute("DELETE FROM strategy")
    con.execute("INSERT INTO state VALUES('demo', ?, 0, 0, ?, ?, ?)", (position, budget, loss_per_lot, time.time()))


def split(position, order):
    """Signed lots. Returns (reduce_only, opening): the part that closes existing exposure and the part that opens."""
    if position == 0 or position * order > 0:
        return 0, order
    closing = (-1 if order < 0 else 1) * min(abs(position), abs(order))
    return closing, order - closing


def intent(alert):
    """Strategy fields -> (name, prev, target, seq) in signed lots, or None for a plain alert. Raises ValueError."""
    keys = ("prev_market_position", "prev_market_position_size", "market_position", "market_position_size")
    if "strategy" not in alert and not any(k in alert for k in keys):
        return None
    name = alert.get("strategy")
    if not (isinstance(name, str) and re.fullmatch(ID_RE, name)):
        raise ValueError("strategy id missing or malformed")
    pos = []
    for d, z in (keys[:2], keys[2:]):
        dv, zv = alert.get(d), alert.get(z)
        if dv not in DIRS or type(zv) is not int or not 0 <= zv <= 1000 or (dv == "flat") != (zv == 0):
            raise ValueError(f"{d}/{z} must be long|short with a positive whole size, or flat with size 0")
        pos.append(DIRS[dv] * zv)
    seq = alert.get("seq")
    if seq is not None and (type(seq) is not int or seq < 0):
        raise ValueError("seq must be a non-negative integer")
    return name, pos[0], pos[1], seq


def lots(x):
    return "flat" if x == 0 else f"{'long' if x > 0 else 'short'} {abs(x)}"


def decide(con, alert, now=None):
    now = time.time() if now is None else now
    if not (isinstance(alert, dict) and isinstance(alert.get("id"), str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", alert["id"])
            and alert.get("side") in ("buy", "sell") and isinstance(alert.get("qty"), int) and 0 < alert["qty"] <= 1000
            and alert.get("symbol", "BTCUSD") == "BTCUSD"):
        return {"decision": "rejected", "reason": "malformed alert (id, side, qty or symbol)"}
    try:
        it = intent(alert)
    except ValueError as e:
        return {"decision": "rejected", "reason": f"malformed strategy fields: {e}", "id": alert["id"]}
    qty = int(alert["qty"]) * (1 if alert["side"] == "buy" else -1)
    if it and it[2] - it[1] != qty:
        return {"decision": "rejected", "id": alert["id"],
                "reason": f"declared transition {lots(it[1])} -> {lots(it[2])} does not match {alert['side']} {alert['qty']}"}
    body = json.dumps(alert, sort_keys=True)
    h = hashlib.sha256(body.encode()).hexdigest()
    con.execute("BEGIN IMMEDIATE")                       # serialize decisions for the account
    try:
        row = con.execute("SELECT payload_hash, receipt FROM events WHERE id=?", (alert["id"],)).fetchone()
        if row:
            con.execute("COMMIT")
            if row[0] != h:
                return {"decision": "rejected", "reason": "same alert id with a different payload", "id": alert["id"],
                        "duplicate": True}
            rec = json.loads(row[1]); rec["duplicate"] = True; rec["note"] = "repeat of an already decided alert: no new order"
            return rec
        con.execute("INSERT INTO events(id, payload_hash, received, payload) VALUES(?,?,?,?)", (alert["id"], h, now, body))
        pos, working, locked, budget, lpl, feed = con.execute(
            "SELECT position, working, locked, budget, loss_per_lot, feed_ts FROM state WHERE account='demo'").fetchone()
        age = now - feed
        rec = {"id": alert["id"], "symbol": alert.get("symbol", "BTCUSD"), "requested": qty, "position_before": pos,
               "feed_age_s": round(age, 2), "decided_at": now}
        review = [r for r in con.execute("SELECT name, believed FROM strategy WHERE account='demo' AND needs_review=1")]
        srow, sync_before = None, True
        if it:
            name, prev, tgt, seq = it
            owners = [r[0] for r in con.execute("SELECT name FROM strategy WHERE account='demo'")]
            srow = con.execute("SELECT believed, last_seq, needs_review FROM strategy WHERE account='demo' AND name=?",
                               (name,)).fetchone()
            rec.update(strategy=name, strategy_position_before=prev, strategy_target=tgt,
                       intent=f"{lots(prev)} -> {lots(tgt)}")
            if any(o != name for o in owners):
                rec.update(decision="hold", allowed_reduce_only=0, allowed_opening=0, blocked=0, position_after=pos,
                           order_sent="nothing sent", reason=f"account position is attributed to {', '.join(o for o in owners if o != name)}; "
                           "ownership of the net position cannot be established, so held for the trader's review")
                con.execute("UPDATE events SET receipt=? WHERE id=?", (json.dumps(rec), alert["id"])); con.execute("COMMIT")
                return rec
            if srow and seq is not None and srow[1] is not None and seq <= srow[1]:
                rec.update(decision="rejected", allowed_reduce_only=0, allowed_opening=0, blocked=0, position_after=pos,
                           order_sent="nothing sent", reason=f"sequence {seq} is not after the last seen {srow[1]}: older or repeated event")
                con.execute("UPDATE events SET receipt=? WHERE id=?", (json.dumps(rec), alert["id"])); con.execute("COMMIT")
                return rec
            believed = srow[0] if srow else prev
            sync_before = not (srow and srow[2]) and prev == believed == pos
        if working:
            rec.update(decision="hold", reason="working orders not yet reconciled; querying order state before acting",
                       allowed_reduce_only=0, blocked=qty)
        else:
            if it:
                close, opening = split(pos, tgt - pos)            # move the account toward the strategy's target
                if close * qty < 0:                               # that would need the opposite side: do nothing
                    close = 0
                if abs(close) > abs(qty):
                    close = qty
                opening = 0 if opening * qty < 0 else opening
            else:
                close, opening = split(pos, qty)
            reasons, blocked = [], 0
            if opening:
                projected = abs(pos + close + opening) * lpl
                if age > FRESH_S:
                    reasons.append(f"feed is {age:.1f}s old (limit {FRESH_S:.0f}s): new risk blocked")
                elif it and not sync_before:
                    reasons.append(f"strategy {it[0]} needs review (it reports {lots(prev)}, account {lots(pos)}"
                                   + ("" if prev != pos else ", after an earlier mismatch")
                                   + "): fresh risk held until the trader reconciles")
                elif not it and review:
                    reasons.append("intent unavailable: a plain alert cannot say whether it closes or opens, and strategy "
                                   + ", ".join(n for n, _ in review) + " has an unreviewed mismatch with the account; "
                                   "fresh risk held until the trader reconciles")
                elif locked:
                    reasons.append("account locked by market health: new risk needs trader re-arm")
                elif projected > budget:
                    reasons.append(f"projected stress loss ${projected:,.0f} > budget ${budget:,.0f}")
                blocked = opening if reasons else 0
            allowed_open = opening - blocked
            new_pos = pos + close + allowed_open
            if it and not close and not opening:
                reasons.append(f"exit requested, account already {lots(pos)}: no order" if tgt == 0 or abs(tgt) < abs(prev)
                               else f"account already {lots(pos)}; nothing to send toward {lots(tgt)}")
            sent = close or allowed_open
            rec.update(decision=("allowed" if not blocked else ("partial" if sent else "blocked")) if sent or blocked else "no_order",
                       allowed_reduce_only=close, allowed_opening=allowed_open, blocked=blocked,
                       position_after=new_pos, reason="; ".join(reasons) or "within policy",
                       order_sent=("paper: " + ", ".join(x for x in (f"{close:+d} reduce-only" if close else "",
                                                                        f"{allowed_open:+d} opening" if allowed_open else "") if x)) if sent else "nothing sent")
            con.execute("UPDATE state SET position=? WHERE account='demo'", (new_pos,))
        if it:
            new_pos = rec.get("position_after", pos)
            needs = int((not sync_before) or tgt != new_pos)
            con.execute("INSERT INTO strategy VALUES('demo', ?, ?, ?, ?) ON CONFLICT(account, name) DO UPDATE SET "
                        "believed=excluded.believed, last_seq=COALESCE(excluded.last_seq, strategy.last_seq), "
                        "needs_review=excluded.needs_review", (it[0], tgt, it[3], needs))
            rec.update(strategy_position_after=tgt, in_sync_after=not needs,
                       sync=("in sync" if not needs else f"needs review: strategy {lots(tgt)}, account {lots(new_pos)}"
                             if tgt != new_pos else f"needs review: both {lots(tgt)} now, after an earlier mismatch"))
        con.execute("UPDATE events SET receipt=? WHERE id=?", (json.dumps(rec), alert["id"]))
        con.execute("COMMIT")
        return rec
    except Exception:
        con.execute("ROLLBACK")
        raise


def strategies(con):
    pos = con.execute("SELECT position FROM state WHERE account='demo'").fetchone()
    return [{"name": n, "believed": b, "account": pos[0] if pos else None, "last_seq": q, "needs_review": bool(r)}
            for n, b, q, r in con.execute("SELECT name, believed, last_seq, needs_review FROM strategy WHERE account='demo'")]


def resync(con, name):
    """Manual recovery by the trader: accept the account's confirmed position as the strategy's position."""
    con.execute("UPDATE strategy SET believed=(SELECT position FROM state WHERE account='demo'), needs_review=0 "
                "WHERE account='demo' AND name=?", (name,))


def set_feed(con, stale):
    con.execute("UPDATE state SET feed_ts=? WHERE account='demo'", (time.time() - (60 if stale else 0),))


def set_locked(con, locked):
    con.execute("UPDATE state SET locked=? WHERE account='demo'", (1 if locked else 0,))


def ledger(con, n=20):
    return [json.loads(r[0]) for r in con.execute("SELECT receipt FROM events WHERE receipt IS NOT NULL ORDER BY received DESC LIMIT ?", (n,))]


if __name__ == "__main__":                                # self-test of the cases in the playbook
    import tempfile
    con = connect(Path(tempfile.mkdtemp()) / "t.sqlite"); reset(con); set_locked(con, True)
    r1 = decide(con, {"id": "tv-1", "side": "sell", "qty": 6, "symbol": "BTCUSD"})
    assert r1["allowed_reduce_only"] == -3 and r1["blocked"] == -3, r1
    r2 = decide(con, {"id": "tv-1", "side": "sell", "qty": 6, "symbol": "BTCUSD"})
    assert r2["duplicate"] and r2["position_after"] == 0, r2
    r3 = decide(con, {"id": "tv-1", "side": "sell", "qty": 7, "symbol": "BTCUSD"})
    assert r3["decision"] == "rejected", r3
    r4 = decide(con, {"id": "tv-2", "side": "sell", "qty": 6, "symbol": "BTCUSD"})        # already flat: all opening
    assert r4["allowed_reduce_only"] == 0 and r4["blocked"] == -6, r4
    reset(con); set_feed(con, stale=True)
    r5 = decide(con, {"id": "tv-3", "side": "sell", "qty": 2, "symbol": "BTCUSD"})        # stale feed, pure exit
    assert r5["allowed_reduce_only"] == -2 and r5["blocked"] == 0, r5
    r6 = decide(con, {"id": "tv-4", "side": "buy", "qty": 2, "symbol": "BTCUSD"})         # stale feed, adds risk
    assert r6["blocked"] == 2, r6
    reset(con, position=3, budget=200)
    r8 = decide(con, {"id": "tv-6", "side": "buy", "qty": 2, "symbol": "BTCUSD"})         # 5 lots x $100 > $200 budget
    assert r8["blocked"] == 2, r8
    reset(con, position=3, budget=1000)
    r7 = decide(con, {"id": "tv-5", "side": "buy", "qty": 2, "symbol": "BTCUSD"})         # within budget
    assert r7["decision"] == "allowed", r7
    t0 = time.perf_counter(); reset(con, budget=1e9)
    for k in range(1000):
        decide(con, {"id": f"perf-{k}", "side": "buy" if k % 2 else "sell", "qty": 1, "symbol": "BTCUSD"})
    assert decide(con, {"id": "<img src=x onerror=alert(1)>", "side": "buy", "qty": 1})["decision"] == "rejected"
    assert decide(con, {"id": "ok-1", "side": "buy", "qty": "1"})["decision"] == "rejected"
    dt = (time.perf_counter() - t0) / 1000 * 1000
    print("all gate tests passed; mean decision latency %.2f ms over 1,000 events" % dt)
