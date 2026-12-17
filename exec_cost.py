"""Execution Cost Detector: what does it really cost to open the two bots' positions on Delta Exchange India?

Every backtest in this folder (replay2.py, study.py, study_v2.py, tqe.py) fills at Delta's hourly MARK price and
pays an assumed 1.5% of the premium per fill. Delta's user guide says mark prices can be constrained by its risk
engine and that realised P&L depends on actual execution prices. This module measures the real cost of the bots'
entries from public order-book snapshots recorded by record_quotes.py (data/quotes/YYYY-MM-DD.jsonl): selling at
the best bid instead of the mark, plus Delta India's option trading fee.

    .venv/bin/python exec_cost.py        # prints the summary, writes data/exec_cost_summary.json

Paper only: reads local files. No keys, no orders, no network.

Per bot entry (sell 1 BTC = 1,000 contracts of each leg), at every snapshot:
  * spread cost = (mark - best bid) x 1 BTC, in $ and as % of the premium at mark (the backtests' 1.5% is a % of mark)
  * fee         = Delta India taker fee on notional, capped at a % of premium, plus 18% GST (see FEES)
  * depth       = best-bid size vs 1,000 contracts. Only the top of the book is recorded: when it is thinner than
                  1 BTC the rest would fill at lower bids, so the cost shown is a LOWER BOUND (flag THIN_BOOK).
The same legs bought back at the best ask are reported as a proxy for stop exits (the backtests charge 1.5% there
too). Not measured: book levels below the top, decision-to-fill delay, settlement fees, real fills.
"""
import calendar
import json
import math
import time
from pathlib import Path

HERE = Path(__file__).parent
QUOTES = HERE / "data" / "quotes"
OUT = HERE / "data" / "exec_cost_summary.json"
HOUR = 3600
CONTRACT_BTC = 0.001            # BTC options contract value (data/live_options.json, product API)
ASSUMED_COST = 0.015            # per fill, as a fraction of the mark premium, in every backtest

# The two bots, as replay2.BOTS (study.py imports them from there). Copied so this module does not depend on the
# study code; tests/test_exec_cost.py checks that they still match.
BOTS = [{"name": "Straddle 3d", "tenor": 72, "min": 48, "otm": 0.0},
        {"name": "Strangle 7d", "tenor": 168, "min": 96, "otm": 0.05}]

# Delta Exchange India option fees, checked 2026-12-15 19:32 UTC from two public sources (copy: data/fee_source.json):
#   https://www.delta.exchange/fees  (Delta Exchange India fee page). Its schedule for Options: taker 0.01%, maker
#     0.01%, settlement 0.01% of notional, premium cap 3.5%; pre-discount taker/maker 0.03%. FAQ: "the option fee is
#     capped at 3.5% of the option premium". "18% GST is applicable on trading fees." "Fees apply on Notional / Order
#     Value" (notional = contracts x 0.001 BTC x BTC index price).
#   https://api.india.delta.exchange/v2/products/P-BTC-45800-181226  (public product spec): taker_commission_rate
#     0.0001, maker_commission_rate 0.0001, product_specs.premium_commission_rate 0.035, contract_value 0.001.
# Selling at the best bid takes liquidity, so the taker rate applies. The page labels 0.01% a discount;
# PREDISCOUNT_FEES shows the cost if the discount ends.
FEES = {"taker_rate": 0.0001, "premium_cap": 0.035, "gst": 0.18, "label": "Delta India taker 0.01% of notional",
        "source": ["https://www.delta.exchange/fees",
                   "https://api.india.delta.exchange/v2/products/P-BTC-45800-181226"],
        "checked_utc": "2026-12-15T19:32:09Z", "verified": True}
PREDISCOUNT_FEES = dict(FEES, taker_rate=0.0003, label="pre-discount taker 0.03% of notional")

NUM = ("strike", "mark", "spot", "oi", "best_bid", "best_ask", "bid_iv", "ask_iv", "mark_iv", "bid_size", "ask_size")
ENTRY_HOURS_UTC = (12, 13)      # backtests decide at the 12:00 UTC bar and fill at the next (13:00) bar


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _r(x, d=2):
    return None if x is None else round(x, d)


def settle_time(symbol):
    """Settlement (unix) of a Delta option symbol kind-underlying-strike-DDMMYY: 12:00 UTC on that date.
    Matches settlement_time in data/live_options.json for every symbol listed there (checked in the tests)."""
    d = symbol.rsplit("-", 1)[-1]
    if len(d) != 6 or not d.isdigit():
        raise ValueError(f"not a dated option symbol: {symbol}")
    return calendar.timegm((2000 + int(d[4:6]), int(d[2:4]), int(d[0:2]), 12, 0, 0))


def parse_snapshot(raw):
    """A recorder line {"t", "cols", "rows"} -> {"t", "spot", "quotes": {symbol: {...}}}. Already parsed: unchanged."""
    if "quotes" in raw:
        return raw
    cols, quotes = raw["cols"], {}
    for row in raw["rows"]:
        r = dict(zip(cols, row))
        sym = r.get("symbol") or ""
        if sym[:1] not in ("C", "P"):
            continue
        try:
            settle = settle_time(sym)
        except ValueError:
            continue
        q = {k: _num(r.get(k)) for k in NUM}
        q.update(kind=sym[0], settle=settle)
        quotes[sym] = q
    spots = sorted(q["spot"] for q in quotes.values() if q["spot"])
    return {"t": int(raw["t"]), "spot": spots[len(spots) // 2] if spots else None, "quotes": quotes}


def choose(snapshot, spec):
    """The bot's entry at this snapshot, by the rule of study.py choose(): among settlements at least spec["min"]
    hours away that list both a call and a put, the one nearest t + spec["tenor"] hours; call strike nearest
    S x (1 + otm), put strike nearest S x (1 - otm). Ties go to the earlier settlement and the lower strike
    (study.py breaks ties by catalogue order). Returns None if nothing qualifies."""
    snap = parse_snapshot(snapshot)
    t, S = snap["t"], snap["spot"]
    if S is None:
        return None
    by = {}
    for sym, q in snap["quotes"].items():
        if q["settle"] - t >= spec["min"] * HOUR and q["strike"] is not None:
            by.setdefault(q["settle"], {}).setdefault(q["kind"], {})[q["strike"]] = sym
    by = {s: v for s, v in by.items() if "C" in v and "P" in v}
    if not by:
        return None
    settle = min(sorted(by), key=lambda s: abs(s - t - spec["tenor"] * HOUR))
    kc = min(sorted(by[settle]["C"]), key=lambda k: abs(k - S * (1 + spec["otm"])))
    kp = min(sorted(by[settle]["P"]), key=lambda k: abs(k - S * (1 - spec["otm"])))
    return {"bot": spec["name"], "settle": settle, "hours_to_settle": round((settle - t) / HOUR, 1),
            "C": (kc, by[settle]["C"][kc]), "P": (kp, by[settle]["P"][kp])}


def leg_cost(symbol, q, side="sell", qty_btc=1.0, spot=None, fees=FEES):
    """Cost of trading qty_btc of one option at the top of the book versus at the mark. side: "sell" or "buy"."""
    sell = side == "sell"
    contracts = int(round(qty_btc / CONTRACT_BTC))
    mark, px = q.get("mark"), q.get("best_bid" if sell else "best_ask")
    size = q.get("bid_size" if sell else "ask_size") or 0.0
    spot = spot or q.get("spot")
    flags = []
    if mark is None or mark <= 0:
        flags.append("NO_MARK"); mark = None
    if px is None or px <= 0:
        flags.append("NO_BID" if sell else "NO_ASK"); px = None
    depth_ok = size >= contracts
    if not depth_ok:
        flags.append("THIN_BOOK")
    out = {"symbol": symbol, "side": side, "qty_btc": qty_btc, "contracts": contracts, "strike": q.get("strike"),
           "mark": mark, "best_bid": q.get("best_bid"), "best_ask": q.get("best_ask"),
           "bid_size": q.get("bid_size"), "ask_size": q.get("ask_size"), "exec_price": px,
           "depth_contracts": size, "depth_fraction": _r(min(1.0, size / contracts) if contracts else None, 3),
           "depth_ok": depth_ok, "premium_at_mark_usd": _r(mark * qty_btc if mark else None),
           "premium_at_exec_usd": _r(px * qty_btc if px else None),
           "spread_cost_usd": None, "fee_usd": None, "fee_capped": None, "all_in_usd": None, "net_cash_usd": None,
           "spread_pct": None, "fee_pct": None, "all_in_pct": None, "flags": flags}
    if px is not None and spot:
        raw = fees["taker_rate"] * contracts * CONTRACT_BTC * spot
        cap = fees["premium_cap"] * contracts * CONTRACT_BTC * px
        fee = min(raw, cap) * (1 + fees["gst"])
        out.update(fee_usd=round(fee, 4), fee_capped=cap < raw,
                   net_cash_usd=round((px * qty_btc - fee) if sell else -(px * qty_btc + fee), 2))
        if mark is not None:
            spread = (mark - px) * qty_btc if sell else (px - mark) * qty_btc
            prem = mark * qty_btc
            out.update(spread_cost_usd=round(spread, 4), all_in_usd=round(spread + fee, 4),
                       spread_pct=_r(100 * spread / prem, 4), fee_pct=_r(100 * fee / prem, 4),
                       all_in_pct=_r(100 * (spread + fee) / prem, 4))
    elif px is not None:
        flags.append("NO_SPOT")
    return out


def assess(snapshot, legs, edge_usd=None, fees=FEES):
    """Cost breakdown for executing `legs` against one order-book snapshot.

    snapshot: a recorder line ({"t", "cols", "rows"}) or parse_snapshot() output.
    legs: symbols (sell 1 BTC each) or dicts {"symbol", "side": "sell"|"buy" (default sell), "qty_btc" (default 1)}.
    edge_usd: the trade's expected edge in $ (e.g. from the Trade Quality Engine). If given, edge_destroyed is True
      when spread + fees >= edge, and also when any leg cannot be priced (no bid/ask/mark: fail closed).
    Percentages (_pct) are percent of the premium at mark, comparable with assumed_cost_pct (1.5).
    total_cost_usd is a lower bound when cost_is_lower_bound is True (top of book thinner than the order)."""
    snap = parse_snapshot(snapshot)
    out_legs = []
    for leg in legs:
        leg = {"symbol": leg} if isinstance(leg, str) else dict(leg)
        side, qty = leg.get("side", "sell"), float(leg.get("qty_btc", 1.0))
        if side not in ("sell", "buy"):
            raise ValueError(f"side must be 'sell' or 'buy', got {side!r}")
        q = snap["quotes"].get(leg["symbol"])
        if q is None:
            out_legs.append({"symbol": leg["symbol"], "side": side, "qty_btc": qty, "all_in_usd": None,
                             "depth_ok": False, "flags": ["NO_QUOTE"]})
            continue
        out_legs.append(leg_cost(leg["symbol"], q, side, qty, q.get("spot") or snap["spot"], fees))
    flags = sorted({f for L in out_legs for f in L["flags"]})
    priced = bool(out_legs) and all(L["all_in_usd"] is not None for L in out_legs)
    res = {"t": snap["t"], "spot": snap["spot"], "legs": out_legs, "priced": priced,
           "assumed_cost_pct": ASSUMED_COST * 100, "fee_schedule": fees["label"],
           "premium_at_mark_usd": None, "spread_cost_usd": None, "fee_usd": None, "total_cost_usd": None,
           "spread_pct": None, "fee_pct": None, "total_pct": None, "assumed_cost_usd": None, "vs_assumed_usd": None,
           "depth_ok": all(L["depth_ok"] for L in out_legs),
           "min_depth_fraction": min((L.get("depth_fraction") or 0.0 for L in out_legs), default=None)}
    res["cost_is_lower_bound"] = not res["depth_ok"]
    if priced:
        prem = sum(L["premium_at_mark_usd"] for L in out_legs)
        spread = sum(L["spread_cost_usd"] for L in out_legs)
        fee = sum(L["fee_usd"] for L in out_legs)
        res.update(premium_at_mark_usd=round(prem, 2), spread_cost_usd=round(spread, 2), fee_usd=round(fee, 2),
                   total_cost_usd=round(spread + fee, 2), spread_pct=_r(100 * spread / prem, 3),
                   fee_pct=_r(100 * fee / prem, 3), total_pct=_r(100 * (spread + fee) / prem, 3),
                   assumed_cost_usd=round(ASSUMED_COST * prem, 2),
                   vs_assumed_usd=round(spread + fee - ASSUMED_COST * prem, 2))
    res["edge_usd"], res["edge_destroyed"], res["edge_after_costs_usd"] = edge_usd, None, None
    if edge_usd is not None:
        res["edge_destroyed"] = (not priced) or (spread + fee) >= edge_usd
        res["edge_after_costs_usd"] = round(edge_usd - spread - fee, 2) if priced else None
        if res["edge_destroyed"]:
            flags = flags + ["EDGE_DESTROYED"]
    res["flags"] = flags
    return res


def bot_legs(entry, side="sell", qty_btc=1.0):
    """Legs for assess() from a choose() result: both options, same side and size."""
    return [{"symbol": entry[k][1], "side": side, "qty_btc": qty_btc} for k in ("C", "P")]


def entries(snapshot, fees=FEES):
    """Both bots' entries at this snapshot: selling 1 BTC of each leg, with the cost breakdown."""
    snap = parse_snapshot(snapshot)
    out = []
    for spec in BOTS:
        o = choose(snap, spec)
        if o is None:
            out.append({"bot": spec["name"], "entry": None})
            continue
        a = assess(snap, bot_legs(o), fees=fees)
        a.update(bot=spec["name"], entry={"settle": o["settle"], "hours_to_settle": o["hours_to_settle"],
                                          "call": o["C"][1], "put": o["P"][1]})
        out.append(a)
    return out


def load_snapshots(folder=None):
    """Every recorded snapshot, oldest first (default folder: QUOTES). Skips a line the recorder is still writing."""
    for f in sorted(Path(folder or QUOTES).glob("*.jsonl")):
        with f.open() as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


def _quantile(xs, q):
    """Linear interpolation between order statistics (numpy's default percentile)."""
    xs = sorted(xs)
    if not xs:
        return None
    pos = (len(xs) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _stats(xs):
    if not xs:
        return {"n": 0, "median": None, "p90": None, "mean": None, "min": None, "max": None, "share_above_assumed": None}
    return {"n": len(xs), "median": _r(_quantile(xs, .5), 3), "p90": _r(_quantile(xs, .9), 3),
            "mean": _r(sum(xs) / len(xs), 3), "min": _r(min(xs), 3), "max": _r(max(xs), 3),
            "share_above_assumed": _r(sum(x > ASSUMED_COST * 100 for x in xs) / len(xs), 3)}


def verdict(st):
    """Plain-language comparison of measured all-in entry cost with the 1.5% assumption."""
    a = ASSUMED_COST * 100
    if not st["n"]:
        return "NO_DATA"
    if st["median"] > a:
        return "ABOVE: typical real cost exceeds 1.5%, so the backtests are optimistic"
    if st["p90"] > a:
        return "MIXED: median within 1.5% but the worst 10% of snapshots exceed it"
    return "WITHIN: median and 90th percentile below 1.5%"


def summarise(snapshots, fees=FEES):
    """Measured cost vs the 1.5% assumption over all snapshots, per bot. Streams: holds only numbers per snapshot."""
    keys = ("sell_all_in", "sell_spread", "sell_fee", "buy_all_in", "sell_all_in_prediscount", "depth", "entry_hours")
    per = {b["name"]: {k: [] for k in keys} | {"no_entry": 0, "unpriced": 0, "thin": 0, "fee_capped": 0}
           for b in BOTS}
    n, first, last, latest = 0, None, None, None
    for raw in snapshots:
        snap = parse_snapshot(raw)
        n += 1
        first = snap["t"] if first is None else min(first, snap["t"])
        if last is None or snap["t"] >= last:
            last, latest = snap["t"], snap
        hour = time.gmtime(snap["t"]).tm_hour
        for spec in BOTS:
            p, o = per[spec["name"]], choose(snap, spec)
            if o is None:
                p["no_entry"] += 1
                continue
            a = assess(snap, bot_legs(o), fees=fees)
            if not a["priced"]:
                p["unpriced"] += 1
                continue
            p["sell_all_in"].append(a["total_pct"]); p["sell_spread"].append(a["spread_pct"])
            p["sell_fee"].append(a["fee_pct"]); p["depth"].append(a["min_depth_fraction"])
            p["thin"] += not a["depth_ok"]
            p["fee_capped"] += any(L["fee_capped"] for L in a["legs"])
            if hour in ENTRY_HOURS_UTC:
                p["entry_hours"].append(a["total_pct"])
            pd = assess(snap, bot_legs(o), fees=PREDISCOUNT_FEES)
            p["sell_all_in_prediscount"].append(pd["total_pct"])
            b = assess(snap, bot_legs(o, side="buy"), fees=fees)
            if b["priced"]:
                p["buy_all_in"].append(b["total_pct"])
    bots = {}
    for name, p in per.items():
        st = _stats(p["sell_all_in"])
        priced = len(p["sell_all_in"])
        bots[name] = {
            "entry_sell_all_in_pct": st, "verdict": verdict(st),
            "entry_sell_spread_pct": _stats(p["sell_spread"]), "entry_sell_fee_pct": _stats(p["sell_fee"]),
            "entry_sell_all_in_prediscount_pct": _stats(p["sell_all_in_prediscount"]),
            "entry_hours_12_13_utc_all_in_pct": _stats(p["entry_hours"]),
            "exit_proxy_buy_all_in_pct": _stats(p["buy_all_in"]),
            "depth": {"snapshots_priced": priced, "best_bid_covers_1btc_both_legs": priced - p["thin"],
                      "share_covered": _r((priced - p["thin"]) / priced, 3) if priced else None,
                      "min_fraction_seen": _r(min(p["depth"]), 3) if p["depth"] else None},
            "snapshots_no_entry": p["no_entry"], "snapshots_unpriced": p["unpriced"],
            "snapshots_fee_capped": p["fee_capped"]}
    meds = [b["entry_sell_all_in_pct"]["median"] for b in bots.values() if b["entry_sell_all_in_pct"]["n"]]
    p90s = [b["entry_sell_all_in_pct"]["p90"] for b in bots.values() if b["entry_sell_all_in_pct"]["n"]]
    a = ASSUMED_COST * 100
    if not meds:
        headline = "No priced snapshots yet: execution cost not measured."
    elif max(meds) > a:
        headline = ("Measured entry cost exceeds the 1.5% per-fill assumption: the backtests are optimistic "
                    "(median " + " / ".join(f"{m:.2f}%" for m in meds) + ").")
    elif max(p90s) > a:
        headline = ("Median entry cost is within the 1.5% assumption, but the worst 10% of snapshots exceed it "
                    "(p90 " + " / ".join(f"{m:.2f}%" for m in p90s) + ").")
    else:
        headline = ("Measured entry cost is below the 1.5% per-fill assumption at the median and 90th percentile "
                    "(median " + " / ".join(f"{m:.2f}%" for m in meds) + ", p90 " + " / ".join(f"{m:.2f}%" for m in p90s)
                    + "), for these snapshots only.")
    return {
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "n_snapshots": n, "first_t": first, "last_t": last,
        "span_hours": _r((last - first) / HOUR, 1) if n else None,
        "assumed_cost_pct": a, "order_btc_per_leg": 1.0,
        "fees": {k: fees[k] for k in ("taker_rate", "premium_cap", "gst", "label", "source", "checked_utc", "verified")},
        "prediscount_taker_rate": PREDISCOUNT_FEES["taker_rate"],
        "headline": headline, "bots": bots,
        "latest": {"t": latest["t"], "spot": latest["spot"], "entries": entries(latest, fees)} if latest else None,
        "caveats": [
            "Top of book only: if the best bid is smaller than 1 BTC the rest fills lower, so cost is a lower bound.",
            "Snapshots every 5 minutes at all hours; the backtests trade at 12:00-13:00 UTC (reported separately).",
            "Exit proxy = buying the same legs back at the best ask in the same snapshot, not at a real stop time.",
            "Fees: taker rate on notional, capped at 3.5% of premium, plus 18% GST. Settlement fees are not included.",
            "Paper only: no orders were placed; nothing here is a real fill."]}


def _pct(x):
    return "   n/a" if x is None else f"{x:5.2f}%"


def main():
    s = summarise(load_snapshots())
    OUT.write_text(json.dumps(s, indent=1))
    utc = lambda t: time.strftime("%d %b %H:%M UTC", time.gmtime(t))
    print(f"Execution cost detector: {s['n_snapshots']} snapshots", end="")
    print(f", {utc(s['first_t'])} to {utc(s['last_t'])} ({s['span_hours']} h)" if s["n_snapshots"] else "")
    f = s["fees"]
    print(f"Fee: {f['label']} x (1 + {f['gst']:.0%} GST), capped at {f['premium_cap']:.1%} of premium "
          f"(checked {f['checked_utc']}: {f['source'][0]})")
    print(f"Assumed in every backtest: {s['assumed_cost_pct']:.1f}% of the mark premium per fill\n")
    for name, b in s["bots"].items():
        st, sp, fe = b["entry_sell_all_in_pct"], b["entry_sell_spread_pct"], b["entry_sell_fee_pct"]
        print(f"{name}: sell 1 BTC per leg at best bid, all-in cost (n={st['n']})")
        print(f"  median {_pct(st['median'])}  p90 {_pct(st['p90'])}  max {_pct(st['max'])}   "
              f"[spread median {_pct(sp['median'])}, fee median {_pct(fe['median'])}]")
        print(f"  -> {b['verdict']}")
        d = b["depth"]
        if d["snapshots_priced"]:
            print(f"  depth: best bid covered 1 BTC on both legs in {d['best_bid_covers_1btc_both_legs']} of "
                  f"{d['snapshots_priced']} snapshots (smallest {d['min_fraction_seen']:.0%} of 1 BTC)")
        pdx, eh, ex = (b["entry_sell_all_in_prediscount_pct"], b["entry_hours_12_13_utc_all_in_pct"],
                       b["exit_proxy_buy_all_in_pct"])
        print(f"  at the pre-discount 0.03% fee: median {_pct(pdx['median'])}, p90 {_pct(pdx['p90'])}")
        print(f"  12:00-13:59 UTC only (n={eh['n']}): median {_pct(eh['median'])}, p90 {_pct(eh['p90'])}")
        print(f"  exit proxy, buy back at best ask (n={ex['n']}): median {_pct(ex['median'])}, p90 {_pct(ex['p90'])}")
        if b["snapshots_no_entry"] or b["snapshots_unpriced"]:
            print(f"  no entry in {b['snapshots_no_entry']} snapshots, unpriced (no bid/mark) in {b['snapshots_unpriced']}")
        print()
    print(s["headline"])
    if s["latest"]:
        print(f"\nLatest snapshot {utc(s['latest']['t'])}, BTC index ${s['latest']['spot']:,.1f}")
        for e in s["latest"]["entries"]:
            if not e.get("entry"):
                print(f"  {e['bot']}: no qualifying settlement")
                continue
            print(f"  {e['bot']} ({e['entry']['hours_to_settle']} h to settlement): premium ${e['premium_at_mark_usd']}"
                  f" at mark, cost ${e['total_cost_usd']} = {_pct(e['total_pct'])} vs ${e['assumed_cost_usd']} assumed"
                  + (f"  flags {','.join(e['flags'])}" if e["flags"] else ""))
            num = lambda x, d=2: "n/a" if x is None else f"{x:,.{d}f}"
            for L in e["legs"]:
                print(f"    {L['symbol']:<22} bid {num(L.get('best_bid'))} ask {num(L.get('best_ask'))} "
                      f"mark {num(L.get('mark'))}  bid size {num(L.get('bid_size'), 0)}  "
                      f"spread ${num(L.get('spread_cost_usd'))} ({_pct(L.get('spread_pct'))})  fee ${num(L.get('fee_usd'))}")
    print(f"\nWrote {OUT.relative_to(HERE)}")


if __name__ == "__main__":
    main()
