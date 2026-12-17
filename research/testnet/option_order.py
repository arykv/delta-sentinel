"""Sentinel-sized short BTC strangle on the Delta India TESTNET (Demo account, no real money).

Approved in chat by Aryan on 17 Dec 2026: "send Sentinel's reduced-size option order to Delta testnet (post-only,
cancels after 60 s)".

  1. Public testnet reads: the nearest BTC option expiry at least MIN_HOURS away that lists strikes near the testnet
     BTCUSD mark +/- 3% (an expiry whose strikes were listed around another BTC level is skipped and reported), the
     call and put strikes nearest those targets (a short strangle), and their tickers (mark, best bid/ask, mark_iv).
  2. Sentinel's supervisor (supervisor.evaluate) checks a request to sell REQ_BTC of that strangle on top of the demo
     account's current book, with a $50 stress budget. Its decision sets the size: APPROVE -> the requested size,
     REDUCE -> order.allowed, BLOCK/HOLD -> nothing is sent.
  3. Dry run (default): print the plan. Nothing is sent.
     --send: one post-only SELL limit per leg (never a market order; limit = max(best ask, mark) rounded UP to the
     tick, or mark x 1.05 when there is no ask, so it rests on the book), wait WAIT_S seconds, cancel whatever is still
     open, then check that nothing is left open. A rejection is recorded and stops the run: no retry, no resize.

Testnet only: delta_testnet.TestnetClient refuses every other host. The key comes from server.testnet_creds()
(environment, or the owner-only ~/.sentinel/testnet.env) and is never printed. server.py opens a gate ledger on import,
so SENTINEL_DB is pointed at a throwaway temp file first and data/ledger.sqlite is not touched.

    .venv/bin/python research/testnet/option_order.py                 # dry run
    .venv/bin/python research/testnet/option_order.py --send          # place, wait 60 s, cancel, verify
"""
import argparse
import calendar
import json
import os
import sys
import tempfile
import time
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB", str(Path(tempfile.mkdtemp(prefix="snt_opt_")) / "ledger.sqlite"))

import delta_testnet as dt  # noqa: E402
import server  # noqa: E402   (only for testnet_creds)
import supervisor  # noqa: E402

REQ_BTC = 0.050          # requested: 50 contracts per leg at 0.001 BTC/contract
BUDGET = 50.0            # same $50 stress budget as the earlier approved test (USD 100 demo wallet)
OTM = 0.03               # strikes nearest mark x (1 +/- 3%)
MIN_HOURS = 20           # nearest expiry at least this far away ...
STRIKE_TOL = 0.01        # ... whose nearest strikes are within 1% of BTC (mark) of each target strike
WAIT_S = 60              # cancel after this many seconds
BOT = "Sentinel testnet strangle"
WALLET_FIELDS = ("asset_symbol", "balance", "available_balance", "order_margin", "position_margin", "blocked_margin",
                 "commission")
POS_FIELDS = ("product_id", "product_symbol", "size", "entry_price", "margin", "realized_pnl")


def now_s():
    return int(time.time())


def parse_t(s):
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))


def ceil_tick(x, tick):
    t = Decimal(str(tick))
    return float((Decimal(str(x)) / t).to_integral_value(rounding=ROUND_CEILING) * t)


def fnum(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None


def pick_strangle(c):
    """Public reads only. Nearest expiry >= MIN_HOURS away; strikes nearest the BTCUSD mark +/- OTM."""
    perp = c.ticker("BTCUSD")
    mark_btc = float(perp["mark_price"])
    prods = c._request("GET", "/v2/products", {"contract_types": "call_options,put_options", "states": "live"},
                       auth=False).get("result") or []
    btc = [p for p in prods if (p.get("underlying_asset") or {}).get("symbol") == "BTC" and p.get("state") == "live"]
    t = now_s()
    exps = sorted({parse_t(p["settlement_time"]) for p in btc if parse_t(p["settlement_time"]) - t >= MIN_HOURS * 3600})
    if not exps:
        raise SystemExit(f"no live BTC option expiry at least {MIN_HOURS} h away on the testnet")
    targets = (("C", "call_options", mark_btc * (1 + OTM)), ("P", "put_options", mark_btc * (1 - OTM)))
    skipped, chosen = [], None
    for settle in exps:
        pick = {}
        for kind, ct, target in targets:
            cands = [p for p in btc if p["contract_type"] == ct and parse_t(p["settlement_time"]) == settle]
            if cands:
                pick[kind] = min(cands, key=lambda p: (abs(float(p["strike_price"]) - target), float(p["strike_price"])))
        # The testnet lists some expiries around a different BTC level (e.g. strikes 52,000+ with BTC near 45,600).
        # Such an expiry has no strike near mark +/- 3%: skip it rather than sell a deep in-the-money option.
        off = {k: abs(float(pick[k]["strike_price"]) - tg) / mark_btc for k, _, tg in targets if k in pick}
        if len(pick) == 2 and max(off.values()) <= STRIKE_TOL:
            chosen = (settle, pick)
            break
        skipped.append({"expiry": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(settle)),
                        "nearest": {k: pick[k]["symbol"] for k in pick},
                        "reason": f"no strike within {STRIKE_TOL:.0%} of mark +/- {OTM:.0%}"})
    if chosen is None:
        raise SystemExit(f"no testnet BTC expiry >= {MIN_HOURS} h away lists strikes near mark +/- {OTM:.0%}: nothing sent")
    settle, pick = chosen
    legs = {}
    for kind, ct, target in targets:
        p = pick[kind]
        tk = c.ticker(p["symbol"])
        q = tk.get("quotes") or {}
        legs[kind] = {"kind": kind, "sym": p["symbol"], "product_id": int(p["id"]), "K": float(p["strike_price"]),
                      "settle": settle, "settlement_time": p["settlement_time"], "target_strike": round(target, 2),
                      "contract_value": float(p["contract_value"]), "tick_size": p["tick_size"],
                      "mark": fnum(tk.get("mark_price")), "bid": fnum(q.get("best_bid")), "ask": fnum(q.get("best_ask")),
                      "bid_size": q.get("bid_size"), "ask_size": q.get("ask_size"), "mark_iv": fnum(q.get("mark_iv")),
                      "spot": fnum(tk.get("spot_price"))}
    return {"btcusd_mark": mark_btc, "btcusd_spot": fnum(perp.get("spot_price")), "expiry": legs["C"]["settlement_time"],
            "hours_to_expiry": round((settle - t) / 3600, 2), "skipped_expiries": skipped, "legs": legs, "read_at": t}


def read_book(c):
    """The demo account's open positions as supervisor positions. Returns (positions, raw summary, note)."""
    if not c.configured():
        return [], [], "no testnet key configured: positions not readable, empty book used"
    try:
        raw = c._request("GET", "/v2/positions/margined").get("result") or []
    except dt.DeltaError as e:
        return [], [], f"positions not readable ({e.code}: {e.message}): empty book used"
    rows, book = [], []
    for r in raw:
        size = int(fnum(r.get("size")) or 0)
        summ = {k: r.get(k) for k in POS_FIELDS}
        if not summ.get("product_symbol"):
            summ["product_symbol"] = (r.get("product") or {}).get("symbol")
        rows.append(summ)
        if size == 0:
            continue
        sym = summ["product_symbol"] or ""
        p = c.product(sym)
        qty = size * float(p["contract_value"])
        if sym == "BTCUSD":
            book.append({"id": sym, "bot": "demo account", "type": "perp", "qty": qty, "entry": fnum(r.get("entry_price")),
                         "sym": sym})
        elif sym.startswith(("C-BTC-", "P-BTC-")):
            tk = c.ticker(sym)
            q = tk.get("quotes") or {}
            book.append({"id": sym, "bot": "demo account", "type": "option", "kind": sym[0], "qty": qty,
                         "K": float(p["strike_price"]), "settle": parse_t(p["settlement_time"]),
                         "mark": fnum(tk.get("mark_price")), "bid": fnum(q.get("best_bid")), "ask": fnum(q.get("best_ask")),
                         "sym": sym})
        else:
            raise SystemExit(f"open position in {sym}, which this script cannot price: nothing sent")
    note = "positions read from GET /v2/positions/margined" + ("" if book else ": no open position (empty book)")
    return book, rows, note


def wallet(c):
    try:
        w = c.wallet_balances()
    except dt.DeltaError as e:
        return {"error": f"{e.code}: {e.message}"}
    bal = [{k: b.get(k) for k in WALLET_FIELDS} for b in w["balances"] if isinstance(b, dict)]
    return {"net_equity": w.get("net_equity"), "balances": [b for b in bal if fnum(b.get("balance")) or b["asset_symbol"] == "USD"]}


def all_open_orders(c):
    env = c._request("GET", "/v2/orders", {"states": "open,pending"})
    return [dt._order_summary(o) for o in (env.get("result") or [])]


def plan(c):
    mkt = pick_strangle(c)
    book, pos_rows, pos_note = read_book(c)
    legs = mkt["legs"]
    S0 = legs["C"]["spot"] or mkt["btcusd_spot"] or mkt["btcusd_mark"]
    req = {"positions": book, "S0": S0, "t0": mkt["read_at"], "budget": BUDGET,
           "order": {"bot": BOT, "qty": REQ_BTC,
                     "legs": [{k: L[k] for k in ("kind", "K", "settle", "mark", "bid", "ask", "sym")} | {"side": "sell"}
                              for L in (legs["C"], legs["P"])]}}
    res = supervisor.evaluate(req)
    o = res["order"]
    size_btc = {"APPROVE": o["requested"], "REDUCE": o["allowed"]}.get(o["decision"], 0.0)
    orders = []
    for k in "CP":
        L = legs[k]
        n = int(round(size_btc / L["contract_value"]))
        if L["ask"]:
            px, basis = ceil_tick(max(L["ask"], L["mark"]), L["tick_size"]), "max(best ask, mark), rounded up to the tick"
        else:
            px, basis = ceil_tick(L["mark"] * 1.05, L["tick_size"]), "no ask: mark x 1.05, rounded up to the tick"
        orders.append({"leg": k, "symbol": L["sym"], "product_id": L["product_id"], "side": "sell", "size": n,
                       "order_type": "limit_order", "limit_price": px, "price_basis": basis, "post_only": True,
                       "reduce_only": False, "client_order_id": f"snt_opt_{mkt['read_at']}_{k.lower()}"})
    return {"market": mkt, "book": book, "positions_raw": pos_rows, "positions_note": pos_note, "S0": S0,
            "budget": BUDGET, "requested_btc": REQ_BTC,
            "supervisor": {"decision": o["decision"], "requested": o["requested"], "allowed": o["allowed"],
                           "stress_before": o["stress_before"], "stress_alone": o["stress_alone"],
                           "stress_full": o["stress_full"], "stress_at_allowed": o["stress_at_allowed"],
                           "premium_per_btc": o["premium_per_btc"], "unit_pnl": o["unit_pnl"],
                           "scenarios": res["scenarios"], "why": o["why"], "flags": res["flags"],
                           "legs_iv0": [{"sym": p["sym"], "iv0": p.get("iv0")} for p in res["positions"]] if res["positions"] else None,
                           "alternatives": [{k: a.get(k) for k in ("name", "size", "stress_after", "fits")} for a in o["alternatives"]]},
            "size_btc": size_btc, "orders": orders if size_btc > 0 else []}


def send(c, p, out):
    rec = {"before": {"wallet": wallet(c), "open_orders": all_open_orders(c)}, "placed": [], "rejected": None}
    for od in p["orders"]:
        if not (1 <= od["size"] <= dt.MAX_ORDER_CONTRACTS):
            rec["rejected"] = {"leg": od["leg"], "local": f"size {od['size']} outside 1..{dt.MAX_ORDER_CONTRACTS}"}
            break
        t = time.time()
        try:
            r = c.place_order(od["product_id"], "sell", od["size"], "limit_order", limit_price=od["limit_price"],
                              client_order_id=od["client_order_id"], post_only=True)
            rec["placed"].append({"leg": od["leg"], "sent_at": round(t, 3), "result": r})
        except dt.DeltaError as e:
            rec["placed"].append({"leg": od["leg"], "sent_at": round(t, 3), "error": e.to_dict(),
                                  "client_order_id": od["client_order_id"]})
            rec["rejected"] = {"leg": od["leg"], "error": e.to_dict()}
            break
        out(f"placed {od['leg']}: {json.dumps(rec['placed'][-1])}")
    if any("result" in pl for pl in rec["placed"]):
        wait = rec["placed"][0]["sent_at"] + WAIT_S - time.time()
        out(f"waiting {max(0, wait):.0f} s before cancelling")
        time.sleep(max(0.0, wait))
    rec["at_60s"], rec["cancels"] = [], []
    sent = {od["client_order_id"]: od for od in p["orders"]}
    for pl in rec["placed"]:
        cid = (pl.get("result") or {}).get("client_order_id") or pl.get("client_order_id")
        od = next(o for o in p["orders"] if o["leg"] == pl["leg"])
        cid = od["client_order_id"] if cid is None else cid
        try:
            st = c.order_by_client_id(cid)
        except dt.DeltaError as e:
            st = {"lookup_error": e.to_dict()}
        rec["at_60s"].append({"leg": pl["leg"], "client_order_id": cid, "status": st})
        if st.get("state") in ("open", "pending") and st.get("id"):
            try:
                rec["cancels"].append({"leg": pl["leg"], "result": c.cancel_order(int(st["id"]), sent[cid]["product_id"])})
            except dt.DeltaError as e:
                rec["cancels"].append({"leg": pl["leg"], "error": e.to_dict()})
    rec["after"] = {"by_client_id": [], "open_orders": all_open_orders(c), "wallet": wallet(c),
                    "positions": read_book(c)[1]}
    tried = [x["client_order_id"] for x in rec["at_60s"]]
    for cid in tried:
        try:
            rec["after"]["by_client_id"].append({"client_order_id": cid, "status": c.order_by_client_id(cid)})
        except dt.DeltaError as e:
            rec["after"]["by_client_id"].append({"client_order_id": cid, "error": e.to_dict()})
    ours = [o for o in rec["after"]["open_orders"] if o.get("client_order_id") in sent]
    rec["after"]["ours_still_open"] = ours
    rec["after"]["nothing_left_open"] = not ours and not rec["after"]["open_orders"]
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true", help="place the two post-only sells, wait 60 s, cancel, verify")
    ap.add_argument("--json", help="also write the full record to this path")
    a = ap.parse_args()
    k, s, src = server.testnet_creds()
    c = dt.TestnetClient(api_key=k or "", api_secret=s or "")
    del k, s
    assert c.base_url == dt.TESTNET_BASE
    log = []

    def out(x):
        print(x, flush=True)
        log.append(x)

    out(f"testnet {c.base_url}; key configured: {c.configured()} (source: {src})")
    p = plan(c)
    out(json.dumps({k: v for k, v in p.items()}, indent=1, default=str))
    rec = {"plan": p, "sent": None}
    if a.send:
        if not c.configured():
            raise SystemExit("--send needs the testnet key: nothing sent")
        if not p["orders"]:
            out(f"Sentinel decision {p['supervisor']['decision']}: nothing sent")
        else:
            rec["sent"] = send(c, p, out)
            out(json.dumps(rec["sent"], indent=1, default=str))
    else:
        out("dry run: nothing sent")
    if a.json:
        Path(a.json).write_text(json.dumps(rec, indent=1, default=str))


if __name__ == "__main__":
    main()
