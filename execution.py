"""Order execution behind the Sentinel gate: client order ids, partial fills, lost acknowledgements, reconciliation.

Modes (SENTINEL_MODE env): "paper" (default, in-process simulated exchange). "testnet" and "production" have no
order-sending code in this prototype: selecting them raises. There is no funded-trading path anywhere.

Rules:
  * every order carries client_order_id = <alert id>-<part>; the exchange de-duplicates on it, so a retry after a
    lost acknowledgement can never create a second order.
  * an order with no acknowledgement is looked up by client_order_id before any retry (never blind resubmit).
  * position used by the gate = sum of confirmed fills; while any order is unresolved the account is "working" and
    new opening risk holds (exits still go out).
  * reconcile(): compares local fills with the exchange's own position; a mismatch blocks new risk until resolved.
"""
import os
import random


def mode():
    m = os.environ.get("SENTINEL_MODE", "paper")
    if m != "paper":
        raise RuntimeError(f"mode {m!r} is not implemented in this prototype; only paper trading exists")
    return m


class PaperExchange:
    """Simulated venue with fault injection for tests and the demo."""

    def __init__(self, position=0, seed=0):
        self.position, self.orders, self.rng = position, {}, random.Random(seed)
        self.drop_next_ack = False
        self.partial_next = None          # fraction of the next order filled now; rest stays open

    def place(self, coid, side_qty, reduce_only):
        if coid in self.orders:           # idempotent on client order id
            return None if self.orders[coid].get("ack_lost") else dict(self.orders[coid])
        q = side_qty
        if reduce_only:                   # venue enforces reduce-only: cannot flip the position
            q = max(-abs(self.position), min(abs(self.position), q)) if self.position * q < 0 else 0
        fill = q if self.partial_next is None else int(q * self.partial_next)
        self.partial_next = None
        self.position += fill
        o = {"coid": coid, "qty": q, "filled": fill, "state": "filled" if fill == q else "partially_filled",
             "reduce_only": reduce_only}
        lost = self.drop_next_ack; self.drop_next_ack = False
        self.orders[coid] = dict(o, ack_lost=lost)
        return None if lost else o

    def query(self, coid):
        o = self.orders.get(coid)
        return None if o is None else {k: v for k, v in o.items() if k != "ack_lost"}

    def fill_rest(self, coid):
        o = self.orders[coid]; rest = o["qty"] - o["filled"]
        self.position += rest; o["filled"] = o["qty"]; o["state"] = "filled"


class OrderManager:
    def __init__(self, exchange):
        mode()
        self.ex, self.local_fills, self.open, self.log, self.sent = exchange, 0, {}, [], set()

    @property
    def working(self):
        return bool(self.open)

    def send(self, alert_id, receipt):
        """Turn a gate receipt into venue orders. Returns per-order outcomes."""
        out = []
        parts = [("exit", receipt.get("allowed_reduce_only", 0), True), ("open", receipt.get("allowed_opening", 0), False)]
        for part, qty, ro in parts:
            if not qty:
                continue
            coid = f"{alert_id}-{part}"
            if coid in self.sent:                             # repeated webhook: already handled, nothing new
                self.log.append(f"{coid}: duplicate, ignored"); continue
            self.sent.add(coid)
            ack = self.ex.place(coid, qty, ro)
            if ack is None:                                   # lost acknowledgement: look it up, do not resend blindly
                ack = self.ex.query(coid)
                self.log.append(f"{coid}: no ack, found by lookup" if ack else f"{coid}: no ack, not found, retried once")
                if ack is None:
                    ack = self.ex.place(coid, qty, ro)
            self.local_fills += ack["filled"]
            if ack["state"] != "filled":
                self.open[coid] = ack
            out.append(ack)
        return out

    def poll(self):
        for coid in list(self.open):
            o = self.ex.query(coid)
            new = o["filled"] - self.open[coid]["filled"]
            self.local_fills += new
            if o["state"] == "filled":
                del self.open[coid]
            else:
                self.open[coid] = o

    def reconcile(self, start_position):
        ok = start_position + self.local_fills == self.ex.position
        return {"ok": ok, "local": start_position + self.local_fills, "exchange": self.ex.position}


if __name__ == "__main__":
    # 1 lost acknowledgement -> lookup, no duplicate
    ex = PaperExchange(position=3); om = OrderManager(ex)
    ex.drop_next_ack = True
    r = om.send("tv-9", {"allowed_reduce_only": -3, "allowed_opening": 0})
    assert len(ex.orders) == 1 and ex.position == 0 and r[0]["filled"] == -3, (ex.orders, ex.position)
    om.send("tv-9", {"allowed_reduce_only": -3})                   # webhook retry with the same id
    assert len(ex.orders) == 1 and ex.position == 0
    assert om.reconcile(3)["ok"]
    # 2 partial fill -> account stays "working" until the rest fills
    ex = PaperExchange(position=3); om = OrderManager(ex)
    ex.partial_next = 0.34
    om.send("tv-10", {"allowed_reduce_only": -3})
    assert om.working and ex.position == 2, ex.position
    ex.fill_rest("tv-10-exit"); om.poll()
    assert not om.working and ex.position == 0 and om.reconcile(3)["ok"]
    # 3 reduce-only cannot flip the position even if asked for too much
    ex = PaperExchange(position=2); om = OrderManager(ex)
    om.send("tv-11", {"allowed_reduce_only": -5})
    assert ex.position == 0
    # 4 position drift (manual trade on the venue) is detected
    ex = PaperExchange(position=3); om = OrderManager(ex); ex.position = 5
    assert not om.reconcile(3)["ok"]
    # 5 non-paper modes refuse to start
    os.environ["SENTINEL_MODE"] = "production"
    try:
        OrderManager(PaperExchange()); raise AssertionError("production mode must refuse")
    except RuntimeError:
        pass
    print("all execution tests passed: lost ack, duplicate retry, partial fill, reduce-only cap, drift, mode guard")
