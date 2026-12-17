"""Admission-flow backtest: how much trading does Sentinel's size-down rule keep, against a hard account limit and
against per-bot checks? Research only; nothing outside research/audit2/out/ is written.

    .venv/bin/python research/audit2/admission_flow.py     # writes research/audit2/out/admission_flow.{json,md}

PRE-REGISTRATION (written 17 Dec 2026 before any of the three variants below was run; not changed after results)

Question. If Delta enforced one whole-account risk budget, how much option volume and fee revenue does Sentinel's
size-down admission keep compared with a hard limit that rejects any order that would breach the budget, and how many
budget breaches does the status quo (each bot checked on its own) allow?

Base. The plain-stops bots exactly as research/policies.py B_stops (stops=True: each bot's own daily 12:00 UTC entry
when flat, 10% trailing stop on each $20,000 sleeve; no health gate, no TQE, no drawdown lock), in the audit's
continuous mode: one $40,000 account, the study's 12 weekly windows (decisions 17 Sep 2026 00:00 - 10 Dec 2026 00:00
UTC, then open positions run to settlement), entry fills one hour after the decision at the recorded Delta MARK close
x (1 - 1.5%), stop exits one hour after the trigger at mark x (1 + 1.5%), modeled margin call closed at 3x cost,
settlement at MARK:BTCUSD, weekly re-arm of stopped bots. Market data come from the recorded caches only (lib.py turns
a cache miss into an error, so no network call is possible). research/audit/engine.py is not changed: its
continuous-mode loop for these flags is copied below with one hook, the admission rule. The copy must reproduce
research/audit/out/modes_B_stops.json (continuous: trades, decisions, final equity, hourly equity and stress) exactly
when the hook admits every request in full (validation run "B_stops_copy"); if it does not, no result is reported.

Budget and stress. B = $3,000 (replay2.BUDGET), the constant v2 and v3 (E_v3_tqe) use in their gate; v3's budget is
not a function of equity, so it is not one here. Stress = the largest loss over v3's admission pair, BTC -5% and +5%,
each with IV +10 points, every leg repriced by study.scen_pnl (Black-Scholes at the IV implied by the leg's current
mark): the function the engine uses for its gate and for its hourly stress path. Same scenarios for all variants.

Requests. A request is the engine's own: at 12:00 UTC a bot that is flat, not stopped and not margin-called, with a
listing whose call and put both have a mark, asks to sell its 1.0 BTC straddle / strangle (B_stops size). When both
bots ask at the same bar they are checked in the engine's order (Straddle 3d, then Strangle 7d); the second check
counts the first's admitted size as part of the account, as the engine's sequential gate does. The variants differ
ONLY in the answer to a request:
  P1 per-bot checks (status quo): admit 1.0 BTC if that bot's own positions plus the order have stress <= B, else 0.
     A bot only asks when flat, so in practice this is the order alone at 1.0 BTC against the full $3,000.
  P2 hard account limit: admit 1.0 BTC if the whole account (all open legs, plus any order admitted earlier in the same
     bar, plus this order at 1.0 BTC) has stress <= B; otherwise reject the whole order (0).
  P3 Sentinel: admit the largest size s in {0, 0.001, ..., 1.000} BTC whose whole-account stress is <= B (0 if none).
  Tolerance: <= B + 1e-6 in all three. supervisor.admit has one more clause (an already over-budget book may take an
  order that does not raise stress); P3 follows the design above, and every P3 request where that clause would give a
  different size is counted and reported (supervisor_clause_differs).

Metrics, per variant: entry requests (no-listing bars separately); admitted in full / partly / rejected; BTC requested
and BTC admitted (sum of sizes); BTC filled (trades); option notional, contracts, premium and Delta fees from
delta_case.policy_row itself (per leg min(0.0001 x spot, 0.035 x premium) x size; entry exact, stop and margin-call
exits estimated as delta_case does, settlement fees excluded) with the fee rates recorded in data/delta_case.json (no
live fetch); hours with whole-account stress > B on the engine's hourly path, the number of separate over-budget
episodes and the peak stress; admission breaches = admitted orders whose projected account stress right after
admission exceeds B (split: raised the account over B / added to an account already over B; and how many of them fit
the budget alone); final equity, max drawdown (engine.path_stats), stops, margin calls (forced liquidations).

Headline comparisons: P3 - P2 in BTC admitted, BTC filled, notional, Delta fees and hours over budget, reported
whatever the sign (held positions drift with the market after entry, so P3, holding more, can spend more hours over
budget than P2); P1 vs P3: P1's admission breaches and hours over budget. Wording rule fixed now: P3 keeps
"materially more" trading than P2 if its BTC admitted is >= 10% above P2's, "little more" if above by less than 10%,
"no more" if equal, "less" if below. The one-sentence verdict is generated from the numbers by the fixed template in
verdict() below.

Sanity check. (a) P3's rule on data/supervisor_presets.json admit_27oct (v3's book at 27 Oct 2026 12:00 UTC: the
Strangle 7d short 0.6 BTC; the Straddle 3d asks for 1.000 BTC) must give supervisor.admit's answer (0.931 BTC) within
0.001 BTC; supervisor.admit is also run live on that preset. (b) At every P3 request in the simulation,
supervisor.admit is run on the same book (open legs at that hour's marks plus same-bar admitted orders) and its
allowed size is compared with P3's (matches within 0.001 BTC, largest difference, and the 27 Oct 2026 12:00 UTC
request if P3's path has one). Differences are explained, not tuned away.

Limits stated with every result: one 12-week window (17 Sep - 10 Dec 2026), one account, two stylised short-volatility
bots, simulated fills at recorded hourly marks with the audit's 1.5% cost, no order-book depth, settlement fees
excluded.
"""
import hashlib
import json
import re
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402  (cache-only market data; imports delta_case)

import delta_case  # noqa: E402
import study  # noqa: E402
import supervisor  # noqa: E402
from audit.engine import _choose, path_stats  # noqa: E402
from replay2 import BOTS, BUDGET, HOUR, SCEN, SLEEVE  # noqa: E402

B = BUDGET
EPS = 1e-6
INC = 0.001
REQ = 1.0                                   # B_stops entry size (policies.B_stops has no "size": engine default 1.0)
LABELS = {"P1": "P1 per-bot checks (status quo)", "P2": "P2 hard account limit", "P3": "P3 Sentinel size-down"}
OUT_JSON = lib.OUT / "admission_flow.json"
OUT_MD = lib.OUT / "admission_flow.md"


def stress(pnl):
    return max(0.0, -float(np.min(pnl))) if len(pnl) else 0.0


def answers(base_bot, base_acct, unit, req):
    """Every rule's answer to one request on one book (the run uses one of them; the others are shadows)."""
    base_bot, base_acct, unit = (np.asarray(x, float) for x in (base_bot, base_acct, unit))
    grid = np.round(np.arange(0, int(round(req / INC)) + 1) * INC, 3)
    loss = np.maximum(0.0, -(base_acct[None, :] + grid[:, None] * unit[None, :]).min(1))
    ok = np.where(loss <= B + EPS)[0]
    st0 = stress(base_acct)
    ok_sup = np.where(loss <= max(B, st0) + EPS)[0]
    alone, full = stress(base_bot + req * unit), stress(base_acct + req * unit)
    return {"P1": req if alone <= B + EPS else 0.0, "P2": req if full <= B + EPS else 0.0,
            "P3": float(grid[ok.max()]) if len(ok) else 0.0,
            "P3_with_supervisor_clause": float(grid[ok_sup.max()]) if len(ok_sup) else 0.0,
            "stress_before": st0, "stress_alone": alone, "stress_full": full}


def simulate(mk, rule, weeks, cost=0.015, delay=1, sup_check=False):
    """research/audit/engine.run(mode="continuous", stress_every=1) for policy B_stops, copied line for line (the
    branches B_stops never reaches, health / TQE / fair / frac / voltarget / ddthr, are left out), with the gate
    replaced by `rule`: "ALL" (admit every request in full = B_stops) or "P1" / "P2" / "P3"."""
    und = mk.und
    T_all = sorted(und)
    trades, timeline, decisions, interventions, requests = [], [], [], [], []
    tid = [0]

    def fresh_bots():
        return [dict(spec=b, cash=SLEEVE, legs=[], peak=SLEEVE, stopped=False, liq=False, pend_entry=None,
                     pend_exit=None, trade=None) for b in BOTS]

    def equity(b):
        return b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"])

    def close_trade(b, t, flow, reason):
        tr = b["trade"]
        tr["flows"] += flow; tr["exit_t"] = t; tr["exit"] = reason; tr["pnl"] = round(tr["flows"], 2)
        trades.append(tr); b["trade"] = None

    def step(t, bots, st, decide, week):
        S = und[t]
        hour = time.gmtime(t).tm_hour
        for b in bots:
            for L in list(b["legs"]):
                if t >= L["settle"]:
                    Ss = und.get(L["settle"], S)
                    pay = L["qty"] * (max(0, Ss - L["K"]) if L["kind"] == "C" else max(0, L["K"] - Ss))
                    b["cash"] += pay; b["trade"]["flows"] += pay
                    b["legs"].remove(L)
                    if not b["legs"]:
                        close_trade(b, t, 0.0, "settled")
            for L in b["legs"]:
                m = mk.mark(L["sym"]).get(t)
                if m is None:
                    st["stale"] += 1
                else:
                    L["last"] = m
            if b["pend_exit"] and t >= b["pend_exit"]:
                flow = sum(L["qty"] * L["last"] * (1 + cost) for L in b["legs"])
                b["cash"] += flow
                if b["legs"]:
                    close_trade(b, t, flow, "stop")
                b["legs"] = []; b["pend_exit"] = None
            if b["pend_entry"] and t >= b["pend_entry"][0]:
                _, o, size, tdec, ctx = b["pend_entry"]; b["pend_entry"] = None
                ms = {k: mk.mark(o[k][1]).get(t) for k in "CP"}
                if all(ms.values()):
                    credit = 0.0
                    for k in "CP":
                        b["legs"].append({"sym": o[k][1], "kind": k, "K": o[k][0], "settle": o["settle"], "qty": -size, "last": ms[k]})
                        b["cash"] += size * ms[k] * (1 - cost); credit += size * ms[k] * (1 - cost)
                    tid[0] += 1
                    b["trade"] = {"id": tid[0], "bot": b["spec"]["name"], "t_decide": tdec, "t_fill": t, "size": size,
                                  "call": o["C"][1], "put": o["P"][1], "settle": o["settle"], "S_fill": S,
                                  "fill_marks": [ms["C"], ms["P"]], "credit": round(credit, 2), "flows": credit,
                                  "week": week, "context": ctx}
            eq = equity(b)
            b["peak"] = max(b["peak"], eq)
            floor = 0.9 * b["peak"]                                          # B_stops: stop_scaled is off
            if b["legs"] and not b["stopped"] and eq < floor:              # B_stops: stops on
                b["stopped"] = True; b["pend_exit"] = t + delay * HOUR
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "stop", "equity": round(eq, 2)})
            im = 0.10 * S * sum(abs(L["qty"]) for L in b["legs"])
            if b["legs"] and eq < 0.5 * im:
                flow = sum(L["qty"] * L["last"] * (1 + 3 * cost) for L in b["legs"])
                b["cash"] += flow
                close_trade(b, t, flow, "margin_call")
                b["legs"] = []; b["liq"] = True; b["pend_exit"] = None
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "margin_call"})
        tot = sum(equity(b) for b in bots)
        st["peak"] = max(st["peak"], tot)
        if decide and hour == 12:
            _decide(t, S, bots, st)
        legs = [L for b in bots for L in b["legs"]]
        stress_h = -min(study.scen_pnl(legs, S, t)) if legs else 0.0
        timeline.append({"t": t, "S": S, "equity": tot, "stress": stress_h, "locked": st["locked"],
                         "size_held": sum(max([abs(L["qty"]) for L in b["legs"]] or [0]) for b in bots),
                         "in_market": any(b["legs"] for b in bots)})

    def _decide(t, S, bots, st):
        joint = [dict(L, bot=b["spec"]["name"]) for b in bots for L in b["legs"]]
        for b in bots:
            if b["legs"] or b["pend_entry"] or b["stopped"] or b["liq"]:
                continue
            o = _choose(mk, b["spec"], t, S)
            if not o or not all(mk.mark(o[k][1]).get(t) for k in "CP"):
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "no_listing"}); continue
            ctx = {"health": None, "locked": st["locked"], "watch": st["watch"]}
            size, why = REQ, None
            if rule != "ALL":
                new = [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -1.0, "last": mk.mark(o[k][1])[t]} for k in "CP"]
                unit = study.scen_pnl(new, S, t)
                own = [L for L in joint if L["bot"] == b["spec"]["name"]]
                base_acct = study.scen_pnl(joint, S, t) if joint else [0.0] * len(SCEN)
                base_bot = study.scen_pnl(own, S, t) if own else [0.0] * len(SCEN)
                a = answers(base_bot, base_acct, unit, REQ)
                size = a[rule]
                if size < REQ:
                    why = {"P1": "bot over budget alone: rejected", "P2": "account over budget: rejected",
                           "P3": "account budget: sized down" if size > 0 else "account budget: no size fits"}[rule]
                after = stress(np.asarray(base_acct) + size * np.asarray(unit))
                rq = {"t": t, "utc": lib.common.utc(t, "%Y-%m-%d %H:%M"), "bot": b["spec"]["name"], "S": round(S, 2),
                      "call": o["C"][1], "put": o["P"][1], "requested": REQ, "admitted": size,
                      "outcome": "full" if size >= REQ - 1e-9 else "partial" if size > 0 else "rejected",
                      "stress_before": round(a["stress_before"], 2), "stress_order_alone": round(a["stress_alone"], 2),
                      "stress_full_order": round(a["stress_full"], 2), "stress_after": round(after, 2),
                      "breach_at_admission": bool(size > 0 and after > B + EPS),
                      "shadow": {k: a[k] for k in ("P1", "P2", "P3", "P3_with_supervisor_clause")}}
                if sup_check:
                    rq["supervisor_admit"] = supervisor_on_book(joint, b["spec"]["name"], o, mk, t, S)
                requests.append(rq)
            ctx["why"] = why
            decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": size, "why": why})
            if size > 0:
                b["pend_entry"] = (t + delay * HOUR, o, size, t, ctx)
                joint = joint + [{"sym": o[k][1], "bot": b["spec"]["name"], "kind": k, "K": o[k][0], "settle": o["settle"],
                                  "qty": -size, "last": mk.mark(o[k][1])[t]} for k in "CP"]

    bots = fresh_bots(); st = dict(locked=False, watch=0, good=0, peak=2 * SLEEVE, stale=0)
    last_t1 = weeks[-1][1]
    end_t = max(T_all)
    bounds = {t0: w for w, (t0, t1) in enumerate(weeks)}
    cur = 0
    for t in [x for x in T_all if weeks[0][0] <= x <= end_t]:
        if t in bounds and bounds[t] > 0:                     # weekly re-arm, as the study's fresh windows
            cur = bounds[t]
            st.update(locked=False, watch=0, good=0, peak=sum(equity(b) for b in bots))
            for b in bots:
                b["stopped"] = False; b["liq"] = False
                if not b["legs"] and not b["pend_entry"]:
                    b["peak"] = equity(b)
        decide = t < last_t1
        step(t, bots, st, decide, cur)
        if not decide and not any(b["legs"] or b["pend_entry"] for b in bots):
            break
    for b in bots:
        if b["legs"]:
            close_trade(b, timeline[-1]["t"], sum(L["qty"] * L["last"] for L in b["legs"]), "open_at_data_end")
    final = sum(b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"]) for b in bots)
    return {"final": final, "stale": st["stale"], "trades": trades, "timeline": timeline, "decisions": decisions,
            "interventions": interventions, "requests": requests}


def supervisor_on_book(joint, bot, o, mk, t, S):
    """supervisor.admit on the same book: open legs (and same-bar admitted orders) at this hour's marks."""
    pos = [{"id": f"{L['sym']}#{i}", "bot": L["bot"], "type": "option", "kind": L["kind"], "K": L["K"],
            "settle": L["settle"], "qty": L["qty"], "mark": L["last"], "sym": L["sym"]} for i, L in enumerate(joint)]
    order = {"bot": bot, "qty": REQ, "legs": [{"kind": k, "K": o[k][0], "settle": o["settle"], "mark": mk.mark(o[k][1])[t],
                                               "sym": o[k][1], "side": "sell"} for k in "CP"]}
    return sup_admit(pos, S, t, order)


def sup_admit(positions, S0, t0, order):
    book = supervisor.Book(positions, S0, t0)
    scen, _ = supervisor.stress_set("admission", 0.05, 0.10)
    grid = [(s, v) for v in supervisor.GRID_V for s in supervisor.GRID_S]
    U, _ = book.unit_pnl(scen)
    Ug, _ = book.unit_pnl(grid)
    r = supervisor.admit(book, U, Ug, B, order, scen)
    return {"allowed": r["allowed"], "decision": r["decision"], "stress_before": r["stress_before"],
            "stress_full": r["stress_full"], "flags": r["flags"]}


# ---- metrics ----------------------------------------------------------------------------------------------------
def slim_path(r):
    tl = r["timeline"]
    return {"t": [x["t"] for x in tl], "equity": [round(x["equity"], 2) for x in tl],
            "stress": [None if x["stress"] is None else round(x["stress"], 1) for x in tl],
            "size_held": [x["size_held"] for x in tl], "in_market": [x["in_market"] for x in tl],
            "locked": [x["locked"] for x in tl]}


def over_budget(tl):
    flags = [x["stress"] > B + EPS for x in tl]
    episodes, prev = 0, False
    for f in flags:
        episodes += f and not prev
        prev = f
    i = max(range(len(tl)), key=lambda j: tl[j]["stress"])
    return {"hours_over_budget": int(sum(flags)), "over_budget_episodes": int(episodes), "hours_on_path": len(tl),
            "hours_in_market": int(sum(x["in_market"] for x in tl)), "peak_stress_usd": round(tl[i]["stress"], 2),
            "peak_stress_utc": lib.common.utc(tl[i]["t"], "%Y-%m-%d %H:%M")}


def fee_rows(runs, rates, at):
    """delta_case.policy_row itself, pointed at this run's ledgers (a temporary directory), nothing re-implemented."""
    saved = delta_case.RUNS
    with tempfile.TemporaryDirectory() as d:
        try:
            delta_case.RUNS = Path(d)
            for k, r in runs.items():
                st = path_stats([x["equity"] for x in r["timeline"]]); st.pop("daily")
                (Path(d) / f"modes_{k}.json").write_text(json.dumps({"continuous": {"trades": r["trades"], "final": r["final"],
                                                                                    "stats": st}}))
            return {k: delta_case.policy_row(k, LABELS.get(k, k), rates, at) for k in runs}
        finally:
            delta_case.RUNS = saved


def metrics(k, r, fee):
    rq = r["requests"]
    adm = [x for x in rq if x["admitted"] > 0]
    br = [x for x in adm if x["breach_at_admission"]]
    st = path_stats([x["equity"] for x in r["timeline"]])
    ex = {}
    for tr in r["trades"]:
        ex[tr["exit"]] = ex.get(tr["exit"], 0) + 1
    return {"label": LABELS[k],
            "entry_requests": len(rq),
            "no_listing_bars": sum(1 for d in r["decisions"] if d["action"] == "no_listing"),
            "admitted_full": sum(1 for x in rq if x["outcome"] == "full"),
            "admitted_partly": sum(1 for x in rq if x["outcome"] == "partial"),
            "rejected": sum(1 for x in rq if x["outcome"] == "rejected"),
            "btc_requested": round(sum(x["requested"] for x in rq), 3),
            "btc_admitted": round(sum(x["admitted"] for x in rq), 3),
            "btc_filled": round(sum(t["size"] for t in r["trades"]), 3),
            "trades": len(r["trades"]),
            "option_contracts": fee["option_contracts"], "option_notional_usd": fee["option_notional_usd"],
            "premium_usd": fee["premium_usd"], "delta_fees_usd": fee["delta_fees_usd"],
            "delta_fees_entry_usd": fee["delta_fees_entry_usd"], "delta_fees_exit_est_usd": fee["delta_fees_exit_est_usd"],
            "admission_breaches": len(br),
            "admission_breaches_raised_over_budget": sum(1 for x in br if x["stress_before"] <= B + EPS),
            "admission_breaches_added_to_over_budget": sum(1 for x in br if x["stress_before"] > B + EPS),
            "admission_breaches_order_fits_alone": sum(1 for x in br if x["stress_order_alone"] <= B + EPS),
            "requests_with_account_already_over_budget": sum(1 for x in rq if x["stress_before"] > B + EPS),
            **over_budget(r["timeline"]),
            "final_equity_usd": round(r["final"], 2), "pnl_usd": round(r["final"] - 2 * SLEEVE, 2),
            "max_drawdown_pct": round(st["mdd"] * 100, 2), "worst_day_pct": round(st["worst_day"] * 100, 2),
            "stops": ex.get("stop", 0), "margin_calls": ex.get("margin_call", 0), "exits": ex,
            "supervisor_clause_differs": sum(1 for x in rq if x["shadow"]["P3_with_supervisor_clause"] != x["shadow"]["P3"]),
            "stale_marks": r["stale"]}


def verdict(m):
    p1, p2, p3 = m["P1"], m["P2"], m["P3"]
    d = (p3["btc_admitted"] / p2["btc_admitted"] - 1) if p2["btc_admitted"] else float("inf")
    e = (p3["delta_fees_usd"] / p2["delta_fees_usd"] - 1) if p2["delta_fees_usd"] else float("inf")
    qual = "materially more" if d >= 0.10 else "little more" if d > 0 else "no more" if d == 0 else "less"
    return (f"On Delta's recorded BTC option marks (17 Sep - 10 Dec 2026, one $40,000 account, two option-selling bots, "
            f"simulated fills), sizing each order down to fit a $3,000 whole-account stress budget kept {qual} trading than "
            f"rejecting orders that breach it: {p3['btc_admitted']:.3f} vs {p2['btc_admitted']:.3f} BTC admitted ({d:+.0%}) "
            f"and ${p3['delta_fees_usd']:,.0f} vs ${p2['delta_fees_usd']:,.0f} in Delta fees ({e:+.0%}), with "
            f"{p3['hours_over_budget']} vs {p2['hours_over_budget']} hours over budget; checking each bot alone (the status "
            f"quo) let {p1['admission_breaches']} orders through that left the account over budget at entry, and it spent "
            f"{p1['hours_over_budget']} of {p1['hours_on_path']} hours over budget."), qual


def post_hoc(runs):
    """POST HOC: added after the first run's results were seen (P3 had the most hours over budget). Descriptive only:
    how far over budget each path went. Not part of the pre-registered design, metrics or verdict."""
    out = {}
    for k, r in runs.items():
        s = np.array([x["stress"] for x in r["timeline"]], float)
        inm = np.array([x["in_market"] for x in r["timeline"]])
        ob = s[s > B + EPS]
        out[k] = {**{f"hours_stress_over_{int(f * B)}": int((s > f * B + EPS).sum()) for f in (1.1, 1.25, 1.5, 2.0)},
                  "excess_dollar_hours_over_budget": round(float((ob - B).sum()), 0),
                  "median_excess_when_over_usd": round(float(np.median(ob - B)), 2) if len(ob) else 0.0,
                  "mean_stress_in_market_usd": round(float(s[inm].mean()), 2) if inm.any() else 0.0}
    return out


def md(res):
    m, ph = res["variants"], res["post_hoc"]["by_variant"]
    assert len({m[k]["hours_on_path"] for k in m}) == 1, "paths differ in length: label hours per variant"
    rows = [("Requests (1 BTC each)", "entry_requests", "{:d}"),
            ("Full / partly / rejected", None, None),
            ("BTC admitted", "btc_admitted", "{:.3f}"),
            ("Option notional", "option_notional_usd", "${:,.0f}"),
            ("Delta fees", "delta_fees_usd", "${:,.0f}"),
            ("Orders admitted over budget", "admission_breaches", "{:d}"),
            (f"Hours over budget (of {m['P1']['hours_on_path']:,})", "hours_over_budget", "{:d}"),
            ("Hours over $4,500 (post hoc)", None, None),
            ("Final equity", "final_equity_usd", "${:,.0f}"),
            ("Max drawdown", "max_drawdown_pct", "{:.1f}%"),
            ("Margin calls", "margin_calls", "{:d}")]
    out = ["# Admission flow: per-bot vs hard limit vs Sentinel", "",
           "$40k, two bots, $3,000 budget, BTC +/-5% with IV +10 pts.", "",
           "| | P1 per-bot | P2 hard limit | P3 Sentinel |", "|---|---|---|---|"]
    for name, key, fmt in rows:
        if key:
            cells = [fmt.format(m[k][key]) for k in ("P1", "P2", "P3")]
        elif name.startswith("Full"):
            cells = [f"{m[k]['admitted_full']} / {m[k]['admitted_partly']} / {m[k]['rejected']}" for k in ("P1", "P2", "P3")]
        else:
            cells = [f"{ph[k]['hours_stress_over_4500']}" for k in ("P1", "P2", "P3")]
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    out += ["", f"**Verdict.** {res['verdict']}", "",
            "**Limits.** One 12-week window, one account, two bots; simulated fills at recorded marks with the audit's "
            "1.5% cost; budget checked at entry only."]
    text = "\n".join(out) + "\n"
    return text, len(re.findall(r"[A-Za-z0-9$][^\s|]*", text))


# =====================================================================================================================
# POST HOC: added 17 Dec 2026 AFTER P1-P3 were run and seen, at the coordinator's request. Not part of the
# pre-registration in the module docstring (whose text and SHA-256 are unchanged); nothing below changes P1-P3.
# =====================================================================================================================
P4_DESIGN = """P4 (POST HOC, designed after P1-P3 were seen) = P3 (Sentinel size-down admission, unchanged) + Sentinel's
existing continuous supervision, applied every hour.
  * Check: at the end of every hourly step t (the moment the engine records the hourly stress path), if whole-account
    stress (study.scen_pnl over every open leg, v3's admission pair) is over B = $3,000, Sentinel builds
    supervisor.Book from the open legs at that hour's marks, calls supervisor.proposals(book, U, Ug, B) and takes the
    recommended proposal (fewest contracts closed, then cheapest) and its qty_after.
  * Legs of a bot whose trailing stop already fired (its exit order is in flight for t+1) are left out of that book,
    since they are being closed anyway; if the rest is within budget no fix is sent (covered_by_pending_stop).
  * Execution, like every order in the engine: one hour later (t+1), after that hour's settlements and stop exits and
    before its entries and 12:00 decisions, buy back the closed size of each leg at the t+1 mark x (1 + 1.5%), the
    engine's stop-exit cost. Size that settled or was stopped in between is skipped (counted). A trade whose legs are
    all closed by fixes ends with exit "reduce_fix"; a bot left flat may ask again at the next 12:00.
  * If no proposal brings stress within budget it is recorded (no_feasible_proposal) and nothing is done.
  * Fees: delta_case.leg_fee on every closed leg (spot = delta_case.spot_at at the fill hour, premium = the price paid,
    mark x (1 + cost), mirroring delta_case's stop-exit estimate that uses the buy-back paid). A stop or margin call
    after a partial fix uses delta_case's stop formula with the size actually left and the buy-back actually paid.
    Everything else exactly as delta_case.policy_row (checked: this fee function reproduces policy_row on P3's ledger).
  * Validation: the same function with supervision switched off must reproduce the P3 run exactly.
  * Delta fees are not deducted from equity, as in P1-P3 (the engine charges only the 1.5% cost)."""
LABELS_POST_HOC = {"P4": "P4 Sentinel size-down + hourly reduce-only fixes (post hoc)"}


def simulate_supervised(mk, weeks, cost=0.015, delay=1, supervise=True):
    """simulate(mk, "P3", weeks) copied, plus the P4_DESIGN supervision when supervise=True. Requests also record the
    size the bot would have been admitted had it been checked before a same-bar order (descriptive only)."""
    und = mk.und
    T_all = sorted(und)
    trades, timeline, decisions, interventions, requests, checks, fixes = [], [], [], [], [], [], []
    tid = [0]
    scen = supervisor.stress_set("admission", 0.05, 0.10)[0]
    grid = [(s, v_) for v_ in supervisor.GRID_V for s in supervisor.GRID_S]

    def fresh_bots():
        return [dict(spec=b, cash=SLEEVE, legs=[], peak=SLEEVE, stopped=False, liq=False, pend_entry=None,
                     pend_exit=None, trade=None, pend_fix=None) for b in BOTS]

    def equity(b):
        return b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"])

    def close_trade(b, t, flow, reason):
        tr = b["trade"]
        tr["flows"] += flow; tr["exit_t"] = t; tr["exit"] = reason; tr["pnl"] = round(tr["flows"], 2)
        trades.append(tr); b["trade"] = None

    def run_fix(b, t, S):
        _, cuts, tdec = b["pend_fix"]; b["pend_fix"] = None
        asked = sum(cuts.values()); done = 0.0
        for L in list(b["legs"]):
            x_req = cuts.get(L["sym"], 0.0)
            held = round(-L["qty"], 3)
            x = round(min(x_req, held), 3)
            if x <= 0:
                continue
            flow = -x * L["last"] * (1 + cost)
            b["cash"] += flow; b["trade"]["flows"] += flow; done += x
            b["trade"].setdefault("fix_closes", []).append({"t": t, "sym": L["sym"], "btc": x, "mark": L["last"],
                                                            "price": L["last"] * (1 + cost)})
            fixes.append({"t": t, "utc": lib.common.utc(t, "%Y-%m-%d %H:%M"), "t_decide": tdec, "bot": b["spec"]["name"],
                          "sym": L["sym"], "btc": x, "mark": L["last"], "S": S, "buyback_usd": round(-flow, 2),
                          "spread_cost_usd": round(x * L["last"] * cost, 2)})
            left = round(held - x, 3)
            if left <= 0:
                b["legs"].remove(L)
            else:
                L["qty"] = -left
        if done < asked - 1e-9:
            fixes.append({"t": t, "bot": b["spec"]["name"], "skipped_btc": round(asked - done, 3)})
        if not b["legs"] and b["trade"]:
            close_trade(b, t, 0.0, "reduce_fix")

    def supervise_hour(t, S, bots, stress_h):
        if stress_h <= B + EPS:
            return
        rows = [(b, L) for b in bots if not b["pend_exit"] for L in b["legs"]]
        excluded = any(b["pend_exit"] and b["legs"] for b in bots)
        ev = {"t": t, "utc": lib.common.utc(t, "%Y-%m-%d %H:%M"), "stress": round(stress_h, 2),
              "stopping_legs_excluded": excluded}
        checks.append(ev)
        if not rows:
            ev["action"] = "covered_by_pending_stop"; return
        pos = [{"id": f"{b['spec']['name']}|{L['sym']}", "bot": b["spec"]["name"], "type": "option", "kind": L["kind"],
                "K": L["K"], "settle": L["settle"], "qty": L["qty"], "mark": L["last"], "sym": L["sym"]} for b, L in rows]
        book = supervisor.Book(pos, S, t)
        U, _ = book.unit_pnl(scen)
        st_book = supervisor.stress_of(U, book.q)[0]
        ev["stress_fix_book"] = round(st_book, 2)
        if st_book <= B + 1e-6:
            ev["action"] = "covered_by_pending_stop" if excluded else "within_budget_in_supervisor_pricing"; return
        Ug, _ = book.unit_pnl(grid)
        _, pick, _ = supervisor.proposals(book, U, Ug, B)
        if pick is None:
            ev["action"] = "no_feasible_proposal"; return
        cuts = {}
        for (b, L), q0, q1 in zip(rows, book.q, pick["qty_after"]):
            x = round(abs(q0) - abs(q1), 3)
            if x > 0:
                cuts.setdefault(b["spec"]["name"], {})[L["sym"]] = x
        for b in bots:
            if b["spec"]["name"] in cuts:
                b["pend_fix"] = (t + delay * HOUR, cuts[b["spec"]["name"]], t)
        ev.update(action="fix_sent", proposal=pick["name"], closed_btc=pick["closed_btc"],
                  contracts=pick["contracts_closed"], stress_after_model=pick["stress_after"],
                  est_cost_usd=pick["est_cost_usd"], cuts=cuts, flags=book.flags)

    def step(t, bots, st, decide, week):
        S = und[t]
        hour = time.gmtime(t).tm_hour
        for b in bots:
            for L in list(b["legs"]):
                if t >= L["settle"]:
                    Ss = und.get(L["settle"], S)
                    pay = L["qty"] * (max(0, Ss - L["K"]) if L["kind"] == "C" else max(0, L["K"] - Ss))
                    b["cash"] += pay; b["trade"]["flows"] += pay
                    b["legs"].remove(L)
                    if not b["legs"]:
                        close_trade(b, t, 0.0, "settled")
            for L in b["legs"]:
                m = mk.mark(L["sym"]).get(t)
                if m is None:
                    st["stale"] += 1
                else:
                    L["last"] = m
            if b["pend_exit"] and t >= b["pend_exit"]:
                flow = sum(L["qty"] * L["last"] * (1 + cost) for L in b["legs"])
                b["cash"] += flow
                if b["legs"]:
                    if b["trade"].get("fix_closes"):
                        b["trade"]["exit_btc_legs"] = round(sum(abs(L["qty"]) for L in b["legs"]), 3)
                        b["trade"]["exit_buyback"] = -flow
                    close_trade(b, t, flow, "stop")
                b["legs"] = []; b["pend_exit"] = None
            if b["pend_fix"] and t >= b["pend_fix"][0]:
                if b["legs"]:
                    run_fix(b, t, S)
                else:
                    fixes.append({"t": t, "bot": b["spec"]["name"], "skipped_btc": round(sum(b["pend_fix"][1].values()), 3)})
                    b["pend_fix"] = None
            if b["pend_entry"] and t >= b["pend_entry"][0]:
                _, o, size, tdec, ctx = b["pend_entry"]; b["pend_entry"] = None
                ms = {k: mk.mark(o[k][1]).get(t) for k in "CP"}
                if all(ms.values()):
                    credit = 0.0
                    for k in "CP":
                        b["legs"].append({"sym": o[k][1], "kind": k, "K": o[k][0], "settle": o["settle"], "qty": -size, "last": ms[k]})
                        b["cash"] += size * ms[k] * (1 - cost); credit += size * ms[k] * (1 - cost)
                    tid[0] += 1
                    b["trade"] = {"id": tid[0], "bot": b["spec"]["name"], "t_decide": tdec, "t_fill": t, "size": size,
                                  "call": o["C"][1], "put": o["P"][1], "settle": o["settle"], "S_fill": S,
                                  "fill_marks": [ms["C"], ms["P"]], "credit": round(credit, 2), "flows": credit,
                                  "week": week, "context": ctx}
            eq = equity(b)
            b["peak"] = max(b["peak"], eq)
            floor = 0.9 * b["peak"]
            if b["legs"] and not b["stopped"] and eq < floor:
                b["stopped"] = True; b["pend_exit"] = t + delay * HOUR
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "stop", "equity": round(eq, 2)})
            im = 0.10 * S * sum(abs(L["qty"]) for L in b["legs"])
            if b["legs"] and eq < 0.5 * im:
                flow = sum(L["qty"] * L["last"] * (1 + 3 * cost) for L in b["legs"])
                b["cash"] += flow
                if b["trade"].get("fix_closes"):
                    b["trade"]["exit_btc_legs"] = round(sum(abs(L["qty"]) for L in b["legs"]), 3)
                    b["trade"]["exit_buyback"] = -flow
                close_trade(b, t, flow, "margin_call")
                b["legs"] = []; b["liq"] = True; b["pend_exit"] = None
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "margin_call"})
        tot = sum(equity(b) for b in bots)
        st["peak"] = max(st["peak"], tot)
        if decide and hour == 12:
            _decide(t, S, bots, st)
        legs = [L for b in bots for L in b["legs"]]
        stress_h = -min(study.scen_pnl(legs, S, t)) if legs else 0.0
        timeline.append({"t": t, "S": S, "equity": tot, "stress": stress_h, "locked": st["locked"],
                         "size_held": sum(max([abs(L["qty"]) for L in b["legs"]] or [0]) for b in bots),
                         "in_market": any(b["legs"] for b in bots)})
        if supervise:
            supervise_hour(t, S, bots, stress_h)

    def _decide(t, S, bots, st):
        joint = [dict(L, bot=b["spec"]["name"]) for b in bots for L in b["legs"]]
        n_held = len(joint)
        for b in bots:
            if b["legs"] or b["pend_entry"] or b["stopped"] or b["liq"]:
                continue
            o = _choose(mk, b["spec"], t, S)
            if not o or not all(mk.mark(o[k][1]).get(t) for k in "CP"):
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "no_listing"}); continue
            ctx = {"health": None, "locked": st["locked"], "watch": st["watch"]}
            size, why = REQ, None
            new = [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -1.0, "last": mk.mark(o[k][1])[t]} for k in "CP"]
            unit = study.scen_pnl(new, S, t)
            own = [L for L in joint if L["bot"] == b["spec"]["name"]]
            base_acct = study.scen_pnl(joint, S, t) if joint else [0.0] * len(SCEN)
            base_bot = study.scen_pnl(own, S, t) if own else [0.0] * len(SCEN)
            a = answers(base_bot, base_acct, unit, REQ)
            size = a["P3"]
            if size < REQ:
                why = "account budget: sized down" if size > 0 else "account budget: no size fits"
            after = stress(np.asarray(base_acct) + size * np.asarray(unit))
            rq = {"t": t, "utc": lib.common.utc(t, "%Y-%m-%d %H:%M"), "bot": b["spec"]["name"], "S": round(S, 2),
                  "call": o["C"][1], "put": o["P"][1], "requested": REQ, "admitted": size,
                  "outcome": "full" if size >= REQ - 1e-9 else "partial" if size > 0 else "rejected",
                  "stress_before": round(a["stress_before"], 2), "stress_order_alone": round(a["stress_alone"], 2),
                  "stress_full_order": round(a["stress_full"], 2), "stress_after": round(after, 2),
                  "breach_at_admission": bool(size > 0 and after > B + EPS),
                  "shadow": {k: a[k] for k in ("P1", "P2", "P3", "P3_with_supervisor_clause")},
                  "same_bar_order_ahead": len(joint) > n_held}
            if len(joint) > n_held:                       # descriptive: the answer had this bot been checked first
                held = joint[:n_held]
                base_first = study.scen_pnl(held, S, t) if held else [0.0] * len(SCEN)
                rq["admitted_if_checked_first"] = answers(base_bot, base_first, unit, REQ)["P3"]
            requests.append(rq)
            ctx["why"] = why
            decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": size, "why": why})
            if size > 0:
                b["pend_entry"] = (t + delay * HOUR, o, size, t, ctx)
                joint = joint + [{"sym": o[k][1], "bot": b["spec"]["name"], "kind": k, "K": o[k][0], "settle": o["settle"],
                                  "qty": -size, "last": mk.mark(o[k][1])[t]} for k in "CP"]

    bots = fresh_bots(); st = dict(locked=False, watch=0, good=0, peak=2 * SLEEVE, stale=0)
    last_t1 = weeks[-1][1]
    end_t = max(T_all)
    bounds = {t0: w for w, (t0, t1) in enumerate(weeks)}
    cur = 0
    for t in [x for x in T_all if weeks[0][0] <= x <= end_t]:
        if t in bounds and bounds[t] > 0:
            cur = bounds[t]
            st.update(locked=False, watch=0, good=0, peak=sum(equity(b) for b in bots))
            for b in bots:
                b["stopped"] = False; b["liq"] = False
                if not b["legs"] and not b["pend_entry"]:
                    b["peak"] = equity(b)
        decide = t < last_t1
        step(t, bots, st, decide, cur)
        if not decide and not any(b["legs"] or b["pend_entry"] for b in bots):
            break
    for b in bots:
        if b["legs"]:
            close_trade(b, timeline[-1]["t"], sum(L["qty"] * L["last"] for L in b["legs"]), "open_at_data_end")
    final = sum(b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"]) for b in bots)
    return {"final": final, "stale": st["stale"], "trades": trades, "timeline": timeline, "decisions": decisions,
            "interventions": interventions, "requests": requests, "checks": checks, "fixes": fixes}


def fees_with_fixes(trades, rates, at):
    """delta_case.policy_row's fee / notional loop, line for line, plus fix closes (delta_case.leg_fee per closed leg)
    and stops after a partial fix (same stop formula, with the size left and the buy-back paid)."""
    tk, pc = rates["taker_commission_rate"], rates["premium_commission_rate"]
    entry_fee = exit_fee = fix_fee = notional = premium = contracts = 0.0
    for t in trades:
        size, S = t["size"], t["S_fill"]
        contracts += 2 * size / 0.001
        notional += 2 * size * S
        premium += sum(t["fill_marks"]) * size
        entry_fee += sum(delta_case.leg_fee(rates, S, m, size) for m in t["fill_marks"])
        for c in t.get("fix_closes", []):
            Sx = at(c["t"])
            fix_fee += delta_case.leg_fee(rates, Sx, c["price"], c["btc"])
            contracts += c["btc"] / 0.001
            notional += c["btc"] * Sx
        if t["exit"] in ("stop", "margin_call"):
            Sx = at(t["exit_t"])
            if t.get("fix_closes"):
                legs_btc, buyback = t["exit_btc_legs"], t["exit_buyback"]
                exit_fee += min(tk * Sx * legs_btc, pc * buyback)
                contracts += legs_btc / 0.001
                notional += legs_btc * Sx
            else:
                buyback = max(t["credit"] - t["pnl"], 0.0)
                exit_fee += min(tk * Sx * size * 2, pc * buyback)
                contracts += 2 * size / 0.001
                notional += 2 * size * Sx
    return {"option_contracts": round(contracts), "option_notional_usd": round(notional), "premium_usd": round(premium, 2),
            "delta_fees_usd": round(entry_fee + exit_fee + fix_fee, 2), "delta_fees_entry_usd": round(entry_fee, 2),
            "delta_fees_exit_est_usd": round(exit_fee, 2), "delta_fees_fix_usd": round(fix_fee, 2)}


def ordering_stats(rq):
    """Descriptive: strangle requests checked after a same-bar straddle order, and what they got."""
    sg = [x for x in rq if x["bot"] == "Strangle 7d"]
    after = [x for x in sg if x["same_bar_order_ahead"]]
    low = [x for x in after if x["admitted"] < 0.1]
    return {"strangle_requests": len(sg), "strangle_requests_after_same_bar_straddle_order": len(after),
            "left_under_0.1_btc": len(low), "of_which_rejected": sum(1 for x in low if x["admitted"] == 0),
            "of_which_partial": sum(1 for x in low if x["admitted"] > 0),
            "would_get_at_least_0.1_if_checked_first": sum(1 for x in low if x["admitted_if_checked_first"] >= 0.1),
            "strangle_under_0.1_btc_all_requests": sum(1 for x in sg if x["admitted"] < 0.1),
            "cases": [{k: x[k] for k in ("utc", "admitted", "admitted_if_checked_first", "stress_before")} for x in low]}


def p4_block(mk, W, runs, fees, m, rates, at):
    t0 = time.time()
    shadow = simulate_supervised(mk, W, supervise=False)
    pj = json.loads(json.dumps({"trades": shadow["trades"], "decisions": shadow["decisions"]}))
    rj = json.loads(json.dumps({"trades": runs["P3"]["trades"], "decisions": runs["P3"]["decisions"]}))
    val = {"supervision_off_reproduces_P3_trades": pj["trades"] == rj["trades"],
           "supervision_off_reproduces_P3_decisions": pj["decisions"] == rj["decisions"],
           "supervision_off_reproduces_P3_path": slim_path(shadow)["equity"] == slim_path(runs["P3"])["equity"]
           and slim_path(shadow)["stress"] == slim_path(runs["P3"])["stress"],
           "supervision_off_final_diff_usd": abs(shadow["final"] - runs["P3"]["final"])}
    f3 = fees_with_fixes(runs["P3"]["trades"], rates, at)
    val["fee_function_reproduces_policy_row_on_P3"] = all(f3[k] == fees["P3"][k] for k in
                                                          ("option_contracts", "option_notional_usd", "premium_usd",
                                                           "delta_fees_usd", "delta_fees_entry_usd", "delta_fees_exit_est_usd"))
    val["passed"] = all(v_ for k, v_ in val.items() if k != "supervision_off_final_diff_usd") and val["supervision_off_final_diff_usd"] < 1e-6
    print("P4 validation", json.dumps(val), flush=True)
    if not val["passed"]:
        raise SystemExit("P4 validation failed: no P4 result reported")
    r4 = simulate_supervised(mk, W, supervise=True)
    fee4 = fees_with_fixes(r4["trades"], rates, at)
    LABELS.update(LABELS_POST_HOC)
    m4 = metrics("P4", r4, fee4)
    m4["delta_fees_fix_usd"] = fee4["delta_fees_fix_usd"]
    fx = [x for x in r4["fixes"] if "btc" in x]
    sent = [c for c in r4["checks"] if c.get("action") == "fix_sent"]
    exec_hours = sorted({x["t"] for x in fx})
    stress_at = {x["t"]: x["stress"] for x in r4["timeline"]}
    m4.update({
        "over_budget_checks": len(r4["checks"]),
        "reduce_only_fixes_sent": len(sent),
        "reduce_only_fixes_applied": len(exec_hours),
        "leg_closes": len(fx),
        "btc_closed_by_fixes": round(sum(x["btc"] for x in fx), 3),
        "btc_skipped_before_execution": round(sum(x.get("skipped_btc", 0.0) for x in r4["fixes"]), 3),
        "fix_buyback_premium_usd": round(sum(x["buyback_usd"] for x in fx), 2),
        "fix_spread_cost_usd": round(sum(x["spread_cost_usd"] for x in fx), 2),
        "fix_cost_usd": round(sum(x["spread_cost_usd"] for x in fx) + fee4["delta_fees_fix_usd"], 2),
        "covered_by_pending_stop": sum(1 for c in r4["checks"] if c.get("action") == "covered_by_pending_stop"),
        "within_budget_in_supervisor_pricing": sum(1 for c in r4["checks"] if c.get("action") == "within_budget_in_supervisor_pricing"),
        "no_feasible_proposal": sum(1 for c in r4["checks"] if c.get("action") == "no_feasible_proposal"),
        "hours_over_budget_after_fixes": m4["hours_over_budget"],
        "hours_still_over_budget_right_after_a_fix": sum(1 for t in exec_hours if stress_at[t] > B + EPS),
        "trades_ended_by_fixes": sum(1 for t in r4["trades"] if t["exit"] == "reduce_fix"),
        "proposals_used": {n: sum(1 for c in sent if c["proposal"] == n) for n in sorted({c["proposal"] for c in sent})}})
    sev = post_hoc({"P4": r4})["P4"]
    p2, p3 = m["P2"], m["P3"]
    h = "cut" if m4["hours_over_budget"] < p3["hours_over_budget"] else "did not cut"
    vtext = (f"Post hoc (designed after P1-P3 were seen): adding Sentinel's hourly reduce-only fixes to its size-down "
             f"admission (P4) {h} hours over budget from {p3['hours_over_budget']} (P3) to {m4['hours_over_budget']} "
             f"(P2: {p2['hours_over_budget']}), using {m4['reduce_only_fixes_applied']} fixes that closed "
             f"{m4['btc_closed_by_fixes']:.3f} BTC for ${m4['fix_cost_usd']:,.0f} in spread and fees, while admitting "
             f"{m4['btc_admitted']:.3f} BTC and earning Delta ${m4['delta_fees_usd']:,.0f} (P3 {p3['btc_admitted']:.3f} BTC, "
             f"${p3['delta_fees_usd']:,.0f}; P2 {p2['btc_admitted']:.3f} BTC, ${p2['delta_fees_usd']:,.0f}); final equity "
             f"${m4['final_equity_usd']:,.0f} vs ${p3['final_equity_usd']:,.0f} (P3) and ${p2['final_equity_usd']:,.0f} (P2).")
    sp = slim_path(r4)
    return {"note": "POST HOC: designed and run after P1-P3 were seen, at the coordinator's request. Not pre-registered; "
                    "P1-P3 numbers and the pre-registration are unchanged.",
            "design": P4_DESIGN, "validation": val, "metrics": m4, "severity": sev, "verdict": vtext,
            "comparison": {"P4_minus_P3": {k: round(m4[k] - p3[k], 3) for k in ("btc_admitted", "option_notional_usd", "delta_fees_usd",
                                                                                  "hours_over_budget", "final_equity_usd", "max_drawdown_pct")},
                           "P4_minus_P2": {k: round(m4[k] - p2[k], 3) for k in ("btc_admitted", "option_notional_usd", "delta_fees_usd",
                                                                                  "hours_over_budget", "final_equity_usd", "max_drawdown_pct")}},
            "ordering": {"P3": ordering_stats(shadow["requests"]), "P4": ordering_stats(r4["requests"])},
            "checks": r4["checks"], "fixes": r4["fixes"], "requests": r4["requests"], "trades": r4["trades"],
            "path": {"t": sp["t"], "equity": sp["equity"], "stress": sp["stress"]},
            "runtime_s": round(time.time() - t0, 1)}


def md_post_hoc(res):
    p = res["post_hoc"]["P4_continuous_supervision"]
    m = dict(res["variants"]); m["P4"] = p["metrics"]
    sev = dict(res["post_hoc"]["by_variant"]); sev["P4"] = p["severity"]
    ks = ("P2", "P3", "P4")
    rows = [("Requests (1 BTC each)", lambda k: f"{m[k]['entry_requests']}"),
            ("Full / partly / rejected", lambda k: f"{m[k]['admitted_full']} / {m[k]['admitted_partly']} / {m[k]['rejected']}"),
            ("BTC admitted", lambda k: f"{m[k]['btc_admitted']:.3f}"),
            ("Option notional", lambda k: f"${m[k]['option_notional_usd']:,.0f}"),
            ("Delta fees", lambda k: f"${m[k]['delta_fees_usd']:,.0f}"),
            ("Orders admitted over budget", lambda k: f"{m[k]['admission_breaches']}"),
            (f"Hours over budget (of {m['P4']['hours_on_path']:,})", lambda k: f"{m[k]['hours_over_budget']}"),
            ("Hours over $4,500", lambda k: f"{sev[k]['hours_stress_over_4500']}"),
            ("Final equity", lambda k: f"${m[k]['final_equity_usd']:,.0f}"),
            ("Max drawdown", lambda k: f"{m[k]['max_drawdown_pct']:.1f}%"),
            ("Stops / margin calls", lambda k: f"{m[k]['stops']} / {m[k]['margin_calls']}"),
            ("Reduce-only fixes applied", lambda k: f"{m[k]['reduce_only_fixes_applied']}" if k == "P4" else "-"),
            ("BTC closed by fixes", lambda k: f"{m[k]['btc_closed_by_fixes']:.3f}" if k == "P4" else "-"),
            ("Cost of fixes (1.5% + fees)", lambda k: f"${m[k]['fix_cost_usd']:,.0f}" if k == "P4" else "-")]
    o = p["ordering"]["P3"]
    out = ["", "## Post hoc, added after seeing P1-P3: P4 = P3 + hourly reduce-only fixes", "",
           "Over budget at an hour's close: supervisor.proposals' recommended cut, filled one hour later at mark + 1.5% "
           "(the engine's stop-exit cost).", "",
           "| | P2 hard limit | P3 Sentinel | P4 Sentinel + fixes |", "|---|---|---|---|"]
    out += [f"| {name} | " + " | ".join(f(k) for k in ks) + " |" for name, f in rows]
    out += ["", f"**Post-hoc verdict.** {p['verdict']}", "",
            f"**Ordering (descriptive).** In P3, {o['strangle_requests_after_same_bar_straddle_order']} strangle requests "
            f"came right after a same-bar straddle order; {o['left_under_0.1_btc']} got under 0.1 BTC "
            f"({o['of_which_partial']} partial, {o['of_which_rejected']} rejected), and "
            f"{o['would_get_at_least_0.1_if_checked_first']} of those would have got at least 0.1 BTC if checked first."]
    text = "\n".join(out) + "\n"
    return text, len(re.findall(r"[A-Za-z0-9$][^\s|]*", text))


def main():
    t_start = time.time()
    mk = study.Market(lib.common.DATA_END)
    W = study.windows()
    rates = json.loads((lib.ROOT / "data" / "delta_case.json").read_text())["fee_rates"]
    at = delta_case.spot_at()

    # 0) validation: the copied loop must reproduce the audited B_stops continuous run exactly
    ref = lib.load_cont("B_stops")
    v = simulate(mk, "ALL", W)
    vj = json.loads(json.dumps({"trades": v["trades"], "decisions": v["decisions"]}))
    vp = slim_path(v)
    val = {"trades_identical": vj["trades"] == ref["trades"], "decisions_identical": vj["decisions"] == ref["decisions"],
           "final_diff_usd": abs(v["final"] - ref["final"]),
           "path_equity_identical": vp["equity"] == ref["path"]["equity"], "path_stress_identical": vp["stress"] == ref["path"]["stress"],
           "path_t_identical": vp["t"] == ref["path"]["t"]}
    val["passed"] = all(val[k] for k in val if k.endswith("identical")) and val["final_diff_usd"] < 1e-6
    # fee function check: delta_case.policy_row on the audited B_stops ledger reproduces data/delta_case.json
    dc = {r["key"]: r for r in json.loads((lib.ROOT / "data" / "delta_case.json").read_text())["policies"]}
    fb = delta_case.policy_row("B_stops", "Plain trailing stops", rates, at)
    val["fee_function_reproduces_delta_case_json"] = all(fb[k] == dc["B_stops"][k] for k in
                                                         ("delta_fees_usd", "option_notional_usd", "option_contracts", "premium_usd"))
    print("validation", json.dumps(val), flush=True)
    if not (val["passed"] and val["fee_function_reproduces_delta_case_json"]):
        raise SystemExit("validation failed: no result reported")

    # 1) the three pre-registered variants
    runs = {k: simulate(mk, k, W, sup_check=(k == "P3")) for k in ("P1", "P2", "P3")}
    fees = fee_rows(runs, rates, at)
    m = {k: metrics(k, runs[k], fees[k]) for k in runs}
    for k in m:
        print(k, json.dumps({x: m[k][x] for x in ("entry_requests", "admitted_full", "admitted_partly", "rejected",
                                                  "btc_admitted", "delta_fees_usd", "hours_over_budget", "admission_breaches",
                                                  "final_equity_usd", "max_drawdown_pct", "margin_calls")}), flush=True)

    # 2) sanity check
    pr = next(p for p in json.loads((lib.ROOT / "data" / "supervisor_presets.json").read_text()) if p["id"] == "admit_27oct")
    legs = [{"kind": L["kind"], "K": L["K"], "settle": L["settle"], "qty": L["qty"], "last": L["mark"]} for L in pr["positions"]]
    new = [{"kind": L["kind"], "K": L["K"], "settle": L["settle"], "qty": -1.0, "last": L["mark"]} for L in pr["order"]["legs"]]
    a = answers([0.0] * len(SCEN), study.scen_pnl(legs, pr["S0"], pr["t0"]), study.scen_pnl(new, pr["S0"], pr["t0"]), pr["order"]["qty"])
    sp = sup_admit(pr["positions"], pr["S0"], pr["t0"], pr["order"])
    rq3 = runs["P3"]["requests"]
    diffs = [abs(x["admitted"] - x["supervisor_admit"]["allowed"]) for x in rq3]
    oct27 = next((x for x in rq3 if x["t"] == pr["t0"]), None)
    sanity = {"preset_admit_27oct": {"book": "v3's book at 27 Oct 2026 12:00 UTC (Strangle 7d short 0.6 BTC); Straddle 3d asks 1.000 BTC",
                                     "p3_rule": a["P3"], "supervisor_admit": sp["allowed"], "supervisor_decision": sp["decision"],
                                     "expected": 0.931, "stress_before_p3": round(a["stress_before"], 2),
                                     "stress_before_supervisor": sp["stress_before"], "match_within_0.001": abs(a["P3"] - sp["allowed"]) <= INC + 1e-9},
              "in_run": {"requests": len(rq3), "matches": sum(1 for d_ in diffs if d_ <= INC + 1e-9),
                         "max_abs_diff_btc": round(max(diffs), 3) if diffs else None,
                         "mismatches": [{k: x[k] for k in ("utc", "bot", "admitted", "stress_before", "supervisor_admit")}
                                        for x, d_ in zip(rq3, diffs) if d_ > INC + 1e-9],
                         "request_27oct_1200": None if oct27 is None else
                         {k: oct27[k] for k in ("utc", "bot", "admitted", "stress_before", "stress_full_order", "supervisor_admit")}}}
    if oct27 is None:
        held = [tr for tr in runs["P3"]["trades"] if tr["t_fill"] <= pr["t0"] < tr["exit_t"]]
        dec = [d_ for d_ in runs["P3"]["decisions"] if d_["t"] == pr["t0"]]
        sanity["in_run"]["why_no_27oct_request"] = {"positions_open_at_27oct_1200": [{k: tr[k] for k in ("bot", "size", "call", "put")} for tr in held],
                                                    "decisions_at_27oct_1200": dec}

    # 3) headline comparisons
    p1, p2, p3 = m["P1"], m["P2"], m["P3"]
    head = {"P3_vs_P2": {"extra_btc_admitted": round(p3["btc_admitted"] - p2["btc_admitted"], 3),
                         "extra_btc_admitted_pct": round((p3["btc_admitted"] / p2["btc_admitted"] - 1) * 100, 1) if p2["btc_admitted"] else None,
                         "extra_btc_filled": round(p3["btc_filled"] - p2["btc_filled"], 3),
                         "extra_option_notional_usd": p3["option_notional_usd"] - p2["option_notional_usd"],
                         "extra_delta_fees_usd": round(p3["delta_fees_usd"] - p2["delta_fees_usd"], 2),
                         "extra_delta_fees_pct": round((p3["delta_fees_usd"] / p2["delta_fees_usd"] - 1) * 100, 1) if p2["delta_fees_usd"] else None,
                         "extra_hours_over_budget": p3["hours_over_budget"] - p2["hours_over_budget"],
                         "extra_admission_breaches": p3["admission_breaches"] - p2["admission_breaches"],
                         "final_equity_diff_usd": round(p3["final_equity_usd"] - p2["final_equity_usd"], 2)},
            "P1_vs_P3": {"P1_admission_breaches": p1["admission_breaches"],
                         "P1_breaches_raised_account_over_budget": p1["admission_breaches_raised_over_budget"],
                         "P1_breaches_added_to_account_already_over": p1["admission_breaches_added_to_over_budget"],
                         "P1_breaches_where_order_fit_alone": p1["admission_breaches_order_fits_alone"],
                         "P3_admission_breaches": p3["admission_breaches"],
                         "hours_over_budget_P1": p1["hours_over_budget"], "hours_over_budget_P3": p3["hours_over_budget"],
                         "P1_extra_btc_admitted_vs_P3": round(p1["btc_admitted"] - p3["btc_admitted"], 3),
                         "P1_extra_delta_fees_vs_P3_usd": round(p1["delta_fees_usd"] - p3["delta_fees_usd"], 2),
                         "final_equity_P1_minus_P3_usd": round(p1["final_equity_usd"] - p3["final_equity_usd"], 2)}}
    vtext, qual = verdict(m)
    spans = {k: {"path_from": lib.common.utc(runs[k]["timeline"][0]["t"], "%Y-%m-%d %H:%M"),
                 "path_to": lib.common.utc(runs[k]["timeline"][-1]["t"], "%Y-%m-%d %H:%M")} for k in runs}
    res = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "script": "research/audit2/admission_flow.py", "preregistration": __doc__,
           "budget_usd": B, "budget_source": "replay2.BUDGET: the constant v2/v3's gate uses (research/audit/engine.py, "
                                              "study.py); not a function of equity",
           "stress_scenarios": [{"btc": s, "iv_pts": round(v_ * 100)} for s, v_ in SCEN],
           "account_usd": 2 * SLEEVE, "bots": BOTS, "requested_size_btc": REQ, "cost": 0.015, "fill_delay_h": 1,
           "data_span_utc": {"decisions_from": lib.common.utc(W[0][0], "%Y-%m-%d %H:%M"),
                             "decisions_to": lib.common.utc(W[-1][1], "%Y-%m-%d %H:%M"),
                             "market_data_end": lib.common.utc(lib.common.DATA_END, "%Y-%m-%d %H:%M"), "paths": spans},
           "fee_rates": rates, "validation": val, "variants": m, "headline": head, "sanity_check": sanity,
           "wording_rule": qual, "verdict": vtext,
           "post_hoc": {"note": "Added after the first run's results were seen (P3 had the most hours over budget). "
                                "Descriptive only: how far over budget each path went. Not part of the pre-registered "
                                "design, metrics or verdict.", "by_variant": post_hoc(runs)},
           "limits": ["One 12-week window (17 Sep - 10 Dec 2026), one $40,000 account, two stylised short-volatility bots.",
                      "Simulated fills at recorded Delta hourly MARK closes with the audit's 1.5% cost; no order-book depth.",
                      "Fees from delta_case.policy_row: entry exact, stop/margin-call exits estimated, settlement fees excluded.",
                      "Admission is checked only at entry; held positions can drift over budget afterwards (counted, not managed).",
                      "Simultaneous requests are checked in the engine's bot order (Straddle 3d first)."],
           "requests": {k: runs[k]["requests"] for k in runs},
           "trades": {k: runs[k]["trades"] for k in runs},
           "paths": {k: {"t": slim_path(runs[k])["t"], "equity": slim_path(runs[k])["equity"], "stress": slim_path(runs[k])["stress"]}
                     for k in runs}}
    res["preregistration_sha256"] = hashlib.sha256(__doc__.encode()).hexdigest()
    # POST HOC (added after P1-P3 were seen): P4 and the ordering count, in their own post_hoc sections
    p4 = p4_block(mk, W, runs, fees, m, rates, at)
    res["post_hoc"]["P4_continuous_supervision"] = p4
    res["post_hoc"]["straddle_first_ordering"] = {"note": "POST HOC, descriptive only (no new variant): strangle requests "
                                                          "checked after a same-bar straddle order.", **p4["ordering"]}
    text, words = md(res)
    text_ph, words_ph = md_post_hoc(res)
    res["md_words"] = words
    res["md_words_post_hoc_section"] = words_ph
    res["runtime_s"] = round(time.time() - t_start, 1)
    OUT_JSON.write_text(json.dumps(res, indent=1))
    OUT_MD.write_text(text + text_ph)
    print("P4:", json.dumps({k: p4["metrics"][k] for k in ("entry_requests", "admitted_full", "admitted_partly", "rejected",
                                                            "btc_admitted", "option_notional_usd", "delta_fees_usd",
                                                            "hours_over_budget", "final_equity_usd", "max_drawdown_pct",
                                                            "stops", "margin_calls", "reduce_only_fixes_applied",
                                                            "btc_closed_by_fixes", "fix_cost_usd",
                                                            "hours_still_over_budget_right_after_a_fix",
                                                            "covered_by_pending_stop", "no_feasible_proposal")}))
    print("P4 verdict:", p4["verdict"])
    print("ordering:", json.dumps({k: {x: v_ for x, v_ in p4["ordering"][k].items() if x != "cases"} for k in p4["ordering"]}))
    print("verdict:", vtext)
    print("sanity:", json.dumps({k: v_ for k, v_ in sanity.items()}, default=str)[:2000])
    print("headline:", json.dumps(head))
    print("post hoc:", json.dumps(res["post_hoc"]["by_variant"]))
    print("md words", words, "runtime", res["runtime_s"], "s")


if __name__ == "__main__":
    main()
