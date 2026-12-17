"""Audit accounting engine (research only; the frozen study code is imported, never changed).

One hourly loop, three accounting modes, with every trade tracked from entry to exit:
  weekly_mark       the study's method: each 7-day window starts flat with $40,000; open positions are marked at the
                    window's last hour at mark price, with no exit cost, and then dropped. Must reproduce
                    study.simulate exactly (checked by research/audit/validate.py).
  weekly_liquidate  same windows, but every open position is bought back at the window's last hour at
                    mark x (1 + liq_cost): an explicit, costed weekly liquidation.
  continuous        one $40,000 account (two $20,000 sleeves) from the first window to the last; positions,
                    cash and trailing peaks carry across week boundaries; decisions stop at the last window's end
                    and open positions then run to settlement (or are marked if the data end first).
Rules kept identical to study.simulate: 12:00 UTC decisions, fills one hour later at mark x (1 - cost), hourly
marks, trailing stops filled one hour later at mark x (1 + cost), modeled margin call (equity < 50% of 10%-of-spot
initial margin) closed at once at 3x cost, settlement at the BTC mark, the v2 joint-stress gate, health hold/lock and
the frozen v3 Trade Quality Engine. What differs in continuous mode, stated rather than hidden:
  * the risk state is re-armed at each week boundary (locks, stopped and margin-called bots), exactly as the study's
    fresh windows implied; the health model used for an hour is the one fitted for the week containing it (fit and
    calibration end before that week starts, as in the study);
  * a bot flat at a week boundary restarts its trailing peak at its current equity (as a fresh study window does);
    a bot holding a position keeps its trailing peak, so the open trade's stop is not loosened by the boundary.
"""
import math
import random
import time

import numpy as np

import study
from health import MarketHealth
from replay2 import BOTS, BUDGET, HOUR, SCEN, SLEEVE

DAY = 86400


def _choose(mk, spec, t, S):
    by = {}
    pool = mk.candidates(t) if hasattr(mk, "candidates") else mk.opts     # indexed catalogue (long histories)
    for o in pool:
        if o["settle"] - t >= spec["min"] * HOUR and o["launch"] <= t:
            by.setdefault(o["settle"], {}).setdefault(o["contract_type"][0].upper(), {})[float(o["strike_price"])] = o["symbol"]
    by = {s: v for s, v in by.items() if "C" in v and "P" in v}
    if not by:
        return None
    settle = min(by, key=lambda s: abs(s - t - spec["tenor"] * HOUR))
    kc = min(by[settle]["C"], key=lambda k: abs(k - S * (1 + spec["otm"])))
    kp = min(by[settle]["P"], key=lambda k: abs(k - S * (1 - spec["otm"])))
    return {"settle": settle, "C": (kc, by[settle]["C"][kc]), "P": (kp, by[settle]["P"][kp])}


class Opts:
    """Index of listings by launch time, so choose() is fast over long catalogues."""

    def __init__(self, mk):
        self.mk = mk

    def choose(self, spec, t, S):
        return _choose(self.mk, spec, t, S)


def _mh_for_week(mk, t0, t1, feats):
    und = mk.und
    all_t = sorted(t for t in und if t <= t1 + 2 * DAY); idx = {t: i for i, t in enumerate(all_t)}
    i0 = idx[[t for t in all_t if t0 <= t <= t1][0]]
    closes = np.array([und[t] for t in all_t])
    cls = type("MH", (MarketHealth,), {"FEATS": feats})
    return cls(closes, slice(i0 - 90 * 24, i0 - 30 * 24), slice(i0 - 30 * 24, i0)), idx


def run(mk, pol, weeks, mode="weekly_mark", cost=0.015, liq_cost=None, delay=1, end_t=None, mh_cache=None,
        rand_fn=None, stress_every=1):
    """Returns {"weeks": [...per-window results...] (weekly modes), "timeline": [...], "trades": [...], ...}.
    rand_fn(t, bot_name, context) -> True to skip an otherwise admissible request (evaluation placebos only)."""
    liq_cost = cost if liq_cost is None else liq_cost
    und = mk.und
    feats = tuple(pol["health"]) if pol.get("health") else None
    T_all = sorted(und); IDX = {t: i for i, t in enumerate(T_all)}
    closes_all = np.array([und[t] for t in T_all])
    mh_cache = {} if mh_cache is None else mh_cache
    week_mh = {}
    if feats:
        for (t0, t1) in weeks:
            k = (t0, feats, id(und))
            if k not in mh_cache:
                mh_cache[k] = _mh_for_week(mk, t0, t1, feats)
            week_mh[t0] = mh_cache[k]
    trades, timeline, decisions, interventions, tqe_log = [], [], [], [], []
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

    def step(t, bots, st, mh_idx, decide, week):
        S = und[t]
        hour = time.gmtime(t).tm_hour
        sig = None
        if mh_idx is not None:
            mh, idx = mh_idx
            sig = mh.at(idx[t])
        if sig and decide:
            st["watch"] = st["watch"] + 1 if sig["health"] < 70 else 0
            st["good"] = st["good"] + 1 if sig["health"] >= 75 else 0
            if sig["health"] < 40 and not st["locked"]:
                st["locked"] = True
                interventions.append({"t": t, "kind": "lock", "health": sig["health"]})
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
            floor = (b["peak"] - 0.1 * b["peak"] * max(abs(L["qty"]) for L in b["legs"])
                     if pol.get("stop_scaled") and b["legs"] else 0.9 * b["peak"])
            if pol["stops"] and b["legs"] and not b["stopped"] and eq < floor:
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
        if pol.get("ddthr") and not st["locked"] and tot < (1 - pol["ddthr"]) * st["peak"]:
            st["locked"] = True
            interventions.append({"t": t, "kind": "dd_lock"})
        if decide and hour == 12:
            _decide(t, S, bots, st, sig)
        stress = None
        if stress_every and len(timeline) % stress_every == 0:
            legs = [L for b in bots for L in b["legs"]]
            stress = -min(study.scen_pnl(legs, S, t)) if legs else 0.0
        timeline.append({"t": t, "S": S, "equity": tot, "stress": stress, "locked": st["locked"],
                         "size_held": sum(max([abs(L["qty"]) for L in b["legs"]] or [0]) for b in bots),
                         "in_market": any(b["legs"] for b in bots)})

    def ctx_of(t, S, b, o, sig, st):
        return {"health": round(sig["health"], 1) if sig else None, "locked": st["locked"], "watch": st["watch"]}

    def _decide(t, S, bots, st, sig):
        i = IDX[t]
        if pol.get("fair") and pol.get("gate"):
            joint = [L for b in bots for L in b["legs"]]
            asks = []
            for b in bots:
                if b["legs"] or b["pend_entry"] or b["stopped"] or b["liq"]:
                    continue
                o = _choose(mk, b["spec"], t, S)
                if not o or not all(mk.mark(o[k][1]).get(t) for k in "CP"):
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "no_listing"}); continue
                ctx = ctx_of(t, S, b, o, sig, st)
                if rand_fn and not st["locked"] and not (sig and st["watch"] >= 2) and rand_fn(t, b["spec"]["name"], ctx):
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": 0.0, "why": "random skip"})
                    continue
                if pol.get("tqe") and not st["locked"] and not (sig and st["watch"] >= 2):
                    q = study._engine(mk).assess(t, S, tuple((k, o[k][0], mk.mark(o[k][1])[t]) for k in "CP"), o["settle"])
                    tqe_log.append(dict(q, bot=b["spec"]["name"]))
                    ctx["tqe_expected_pnl"] = q.get("expected_pnl"); ctx["tqe_decision"] = q["decision"]
                    if q["decision"] == "SKIP":
                        decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": 0.0, "why": "tqe skip",
                                          "ctx": ctx})
                        continue
                asks.append((b, o, ctx))
            if asks:
                size, why = 1.0, None
                if st["locked"]:
                    size, why = 0.0, "risk locked"
                elif sig and st["watch"] >= 2:
                    size, why = 0.0, "health hold"
                else:
                    base = study.scen_pnl(joint, S, t) if joint else [0.0] * len(SCEN)
                    unit = [0.0] * len(SCEN)
                    for b, o, _ in asks:
                        u = study.scen_pnl([{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -1.0,
                                             "last": mk.mark(o[k][1])[t]} for k in "CP"], S, t)
                        unit = [x + y for x, y in zip(unit, u)]
                    size = 0.0
                    for s_ in [x / 10 for x in range(10, 0, -1)]:
                        if -min(x + s_ * u for x, u in zip(base, unit)) <= BUDGET:
                            size = s_; break
                    if size < 1.0:
                        why = "budget"
                for b, o, ctx in asks:
                    ctx["why"] = why
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": size, "why": why})
                    if size > 0:
                        b["pend_entry"] = (t + delay * HOUR, o, size, t, ctx)
        else:
            joint = [L for b in bots for L in b["legs"]]
            for b in bots:
                if b["legs"] or b["pend_entry"] or b["stopped"] or b["liq"]:
                    continue
                o = _choose(mk, b["spec"], t, S)
                if not o or not all(mk.mark(o[k][1]).get(t) for k in "CP"):
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "no_listing"}); continue
                ctx = ctx_of(t, S, b, o, sig, st)
                size, why = pol.get("size", 1.0), None
                if pol.get("frac"):
                    size = max(0.01, round(pol["frac"] * sum(equity(x) for x in bots) / (2 * SLEEVE), 2))
                if pol.get("voltarget"):
                    rr = np.diff(np.log(closes_all[i - 168:i + 1]))
                    size = max(0.1, min(1.0, math.floor(10 * pol["voltarget"] / math.sqrt(float((rr ** 2).mean()) * 8760)) / 10))
                if rand_fn and rand_fn(t, b["spec"]["name"], ctx):
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": 0.0, "why": "random skip"})
                    continue
                if st["locked"]:
                    size, why = 0.0, "risk locked"
                elif sig and st["watch"] >= 2:
                    size, why = 0.0, "health hold"
                elif pol.get("gate"):
                    new = [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -1.0, "last": mk.mark(o[k][1])[t]} for k in "CP"]
                    base = study.scen_pnl(joint, S, t) if joint else [0.0] * len(SCEN)
                    unit = study.scen_pnl(new, S, t)
                    size = 0.0
                    for s in [x / 10 for x in range(10, 0, -1)]:
                        if -min(x + s * u for x, u in zip(base, unit)) <= BUDGET:
                            size = s; break
                    if size < 1.0:
                        why = "budget"
                ctx["why"] = why
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": size, "why": why})
                if size > 0:
                    b["pend_entry"] = (t + delay * HOUR, o, size, t, ctx)
                    joint = joint + [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -size, "last": mk.mark(o[k][1])[t]} for k in "CP"]

    out = {"mode": mode, "weeks": []}
    if mode in ("weekly_mark", "weekly_liquidate"):
        for w, (t0, t1) in enumerate(weeks):
            bots = fresh_bots(); st = dict(locked=False, watch=0, good=0, peak=2 * SLEEVE, stale=0)
            start = len(timeline)
            for t in [x for x in T_all if t0 <= x <= t1]:
                step(t, bots, st, week_mh.get(t0), True, w)
            for b in bots:
                if b["legs"]:
                    if mode == "weekly_mark":
                        close_trade(b, t1, sum(L["qty"] * L["last"] for L in b["legs"]), "week_end_mark")
                    else:
                        flow = sum(L["qty"] * L["last"] * (1 + liq_cost) for L in b["legs"])
                        b["cash"] += flow; close_trade(b, t1, flow, "week_end_liquidation"); b["legs"] = []
            final = sum(b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"]) for b in bots)
            out["weeks"].append({"t0": t0, "t1": t1, "final": final, "pnl": final / (2 * SLEEVE) - 1, "stale": st["stale"],
                                 "timeline_from": start, "timeline_to": len(timeline)})
    else:
        bots = fresh_bots(); st = dict(locked=False, watch=0, good=0, peak=2 * SLEEVE, stale=0)
        last_t1 = weeks[-1][1]
        end_t = end_t or max(T_all)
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
            step(t, bots, st, week_mh.get(weeks[cur][0]) if decide else None, decide, cur)
            if not decide and not any(b["legs"] or b["pend_entry"] for b in bots):
                break
        for b in bots:
            if b["legs"]:
                close_trade(b, timeline[-1]["t"], sum(L["qty"] * L["last"] for L in b["legs"]), "open_at_data_end")
        out["final"] = sum(b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"]) for b in bots)
        out["stale"] = st["stale"]
    out.update(trades=trades, timeline=timeline, decisions=decisions, interventions=interventions, tqe_log=tqe_log)
    return out


def path_stats(eq, start=2 * SLEEVE, hours_per_day=24):
    """Drawdown, recovery and daily-return tail from an hourly equity path."""
    eq = np.asarray(eq, float)
    peak = np.maximum.accumulate(np.concatenate([[start], eq]))[1:]
    dd = eq / peak - 1
    under, longest = 0, 0
    for e, p in zip(eq, peak):
        under = under + 1 if e < p - 1e-6 else 0
        longest = max(longest, under)
    d = np.concatenate([[start], eq[hours_per_day - 1::hours_per_day]])
    daily = np.diff(d) / d[:-1]
    k = max(1, int(len(daily) * 0.05))
    return {"mdd": float(dd.min()), "longest_underwater_h": int(longest),
            "es5_daily": float(np.sort(daily)[:k].mean()) if len(daily) else 0.0,
            "worst_day": float(daily.min()) if len(daily) else 0.0, "n_days": int(len(daily)), "daily": daily}
