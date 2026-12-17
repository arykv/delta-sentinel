"""Two bots, three paths, Delta's own historical marks.

    python replay2.py --window 2026-11-28:2026-12-09 --out data/replay_crash.json
    python replay2.py --window 2026-10-24:2026-11-04 --out data/replay_quiet.json   # control, chosen before tuning

The claim tested: two different-looking automations, each inside its own trailing stop, can both be short BTC
volatility and lose together. A per-subscription stop sees each one alone; Sentinel checks every NEW order
against the trader's account-level stress budget before it is placed.

Frozen policy (fixed before looking at the crash window):
  bot 1 "Straddle 3d"  every day at the 12:00 UTC bar close, if flat: sell 1 BTC ATM straddle; expiry = listed
                       expiry closest to 72 h ahead (>= 48 h); strike = listed strike nearest MARK:BTCUSD.
  bot 2 "Strangle 7d"  every day at the 12:00 UTC bar close, if flat: sell 1 BTC strangle, put ~5% below and
                       call ~5% above spot; expiry closest to 168 h ahead (>= 96 h).
  fills                next hourly bar's mark, minus a simulated half-spread of 1.5% of the mark (labelled).
  stops                each bot: trailing stop at 10% below its own sleeve's running peak equity -> close, stop.
  Sentinel (path C)    stops as in B, plus a pre-order gate: an entry is allowed only at the size (0.1 BTC
                       steps) whose projected joint stress loss, all open legs plus the new order under the same
                       scenarios (spot -5%/+5% x IV +10 pts), stays within the trader's budget ($3,000 = 7.5% of
                       $40,000). Market health < 40 (top-1% bar) locks all new risk until the trader re-arms;
                       health < 70 for two bars holds new entries. Sentinel never adds trades and keeps every exit.
  margin               each sleeve isolated; modeled 10% of spot per short BTC, 50% maintenance (labelled).
"""
import argparse
import calendar
import json
import math
import time
from pathlib import Path

import numpy as np
from scipy.optimize import brentq
from scipy.stats import norm

from health import MarketHealth
from marketdata import candles, expired_btc_options, manifest

HERE = Path(__file__).parent
HOUR = 3600
COST = 0.015
SLEEVE = 20000.0
BUDGET = 3000.0
SCEN = [(-0.05, 0.10), (0.05, 0.10)]
BOTS = [{"name": "Straddle 3d", "tenor": 72, "min": 48, "otm": 0.0},
        {"name": "Strangle 7d", "tenor": 168, "min": 96, "otm": 0.05}]


def ts(d):
    return calendar.timegm(time.strptime(d, "%Y-%m-%d"))


def bs(S, K, T, v, kind):
    T = max(T, 1e-6); v = max(v, 1e-3)
    d1 = (math.log(S / K) + .5 * v * v * T) / (v * math.sqrt(T)); d2 = d1 - v * math.sqrt(T)
    return S * norm.cdf(d1) - K * norm.cdf(d2) if kind == "C" else K * norm.cdf(-d2) - S * norm.cdf(-d1)


def implied_vol(price, S, K, T, kind):
    intrinsic = max(0.0, S - K) if kind == "C" else max(0.0, K - S)
    if T <= 0 or price <= intrinsic + 1e-6:
        return 0.3
    try:
        return brentq(lambda v: bs(S, K, T, v, kind) - price, 0.01, 6.0)
    except ValueError:
        return 0.3


def scenario_pnl(legs, S, t):
    """P&L of `legs` under each scenario, repricing with IVs implied by their current marks."""
    out = []
    for dS, dv in SCEN:
        chg = 0.0
        for L in legs:
            T = (L["settle"] - t) / (365 * 86400)
            iv = implied_vol(L["last"], S, L["K"], T, L["kind"])
            chg += L["qty"] * (bs(S * (1 + dS), L["K"], T, iv + dv, L["kind"]) - bs(S, L["K"], T, iv, L["kind"]))
        out.append(chg)
    return out


class Bot:
    def __init__(self, spec):
        self.spec, self.cash, self.legs = spec, SLEEVE, []
        self.peak, self.stopped, self.liquidated, self.pending, self.log = SLEEVE, False, False, None, []

    def equity(self, marks, t):
        return self.cash + sum(L["qty"] * marks[L["sym"]].get(t, L["last"]) for L in self.legs)


def run(window, out):
    t0, t1 = (ts(x) for x in window.split(":"))
    und = candles("MARK:BTCUSD", t0 - 120 * 86400, t1 + 2 * 86400)
    all_t = sorted(und); idx = {t: i for i, t in enumerate(all_t)}
    times = [t for t in all_t if t0 <= t <= t1]
    closes = np.array([und[t] for t in all_t]); i0 = idx[times[0]]
    fit, calib = slice(i0 - 90 * 24, i0 - 30 * 24), slice(i0 - 30 * 24, i0)
    mh = MarketHealth(closes, fit, calib)
    opts = expired_btc_options(); marks = {}

    def M(sym):
        if sym not in marks:
            marks[sym] = candles("MARK:" + sym, t0 - 9 * 86400, t1 + 9 * 86400)
        return marks[sym]

    def choose(spec, t, S):
        by = {}
        for o in opts:
            settle = calendar.timegm(time.strptime(o["settlement_time"], "%Y-%m-%dT%H:%M:%SZ"))
            launch = calendar.timegm(time.strptime(o["launch_time"][:19], "%Y-%m-%dT%H:%M:%S"))
            if settle - t >= spec["min"] * HOUR and launch <= t:
                by.setdefault(settle, {}).setdefault(o["contract_type"][0].upper(), {})[float(o["strike_price"])] = o["symbol"]
        by = {s: v for s, v in by.items() if "C" in v and "P" in v}
        if not by:
            return None
        settle = min(by, key=lambda s: abs(s - t - spec["tenor"] * HOUR))
        kc = min(by[settle]["C"], key=lambda k: abs(k - S * (1 + spec["otm"])))
        kp = min(by[settle]["P"], key=lambda k: abs(k - S * (1 - spec["otm"])))
        return {"settle": settle, "C": (kc, by[settle]["C"][kc]), "P": (kp, by[settle]["P"][kp])}

    paths = {p: [Bot(b) for b in BOTS] for p in ("A_unmanaged", "B_stops", "C_sentinel")}
    gate = {"locked": False, "watch": 0, "log": []}
    timeline = []
    for t in times:
        S, i = und[t], idx[t]
        h = mh.at(i)
        hour = time.gmtime(t - HOUR).tm_hour + 1
        row = {"t": t, "S": round(S, 1), "health": h["health"], "p": h["p"], "top": h["top"], "parts": h["parts"]}
        # market health state for the Sentinel path (evaluated on completed data at t)
        gate["watch"] = gate["watch"] + 1 if h["health"] < 70 else 0
        if h["health"] < 40 and not gate["locked"]:
            gate["locked"] = True
            gate["log"].append({"t": t, "text": f"market health {h['health']:.0f} (top {(1 - h['p']) * 100:.1f}% bar, "
                                                f"driver {h['top']}): all new risk locked until the trader re-arms"})
        for pname, bots in paths.items():
            stop_on, sentinel = pname != "A_unmanaged", pname == "C_sentinel"
            for b in bots:
                for L in list(b.legs):                                   # settlement
                    if t >= L["settle"]:
                        Ss = und.get(L["settle"], S)
                        b.cash += L["qty"] * (max(0, Ss - L["K"]) if L["kind"] == "C" else max(0, L["K"] - Ss))
                        b.legs.remove(L)
                for L in b.legs:
                    L["last"] = marks[L["sym"]].get(t, L["last"])
                if b.pending:                                            # fill an order decided one bar earlier
                    o, size = b.pending; b.pending = None
                    if all(t in M(o[k][1]) for k in "CP") and size > 0:
                        for kind in "CP":
                            K, sym = o[kind]; p = marks[sym][t]
                            b.legs.append({"sym": sym, "kind": kind, "K": K, "settle": o["settle"], "qty": -size, "last": p})
                            b.cash += size * p * (1 - COST)
                        b.log.append({"t": t, "text": f"{b.spec['name']}: sold {size:.1f} BTC {o['P'][0]:.0f}P/{o['C'][0]:.0f}C"})
                eq = b.equity(marks, t)
                if stop_on and not b.stopped and b.legs:
                    b.peak = max(b.peak, eq)
                    if eq < 0.9 * b.peak:
                        for L in b.legs:
                            b.cash += L["qty"] * marks[L["sym"]].get(t, L["last"]) * (1 + COST)
                        b.legs = []; b.stopped = True
                        b.log.append({"t": t, "text": f"{b.spec['name']}: trailing stop at ${eq:,.0f} (peak ${b.peak:,.0f})"})
                elif stop_on:
                    b.peak = max(b.peak, eq)
                im = 0.10 * S * sum(abs(L["qty"]) for L in b.legs)
                if b.legs and b.equity(marks, t) < 0.5 * im:
                    for L in b.legs:
                        b.cash += L["qty"] * marks[L["sym"]].get(t, L["last"]) * (1 + 3 * COST)
                    b.legs = []; b.liquidated = True
                    b.log.append({"t": t, "text": f"{b.spec['name']}: modeled margin call"})
            # new orders at 12:00 UTC
            joint_now = [L for b in bots for L in b.legs]
            for b in bots:
                if hour != 12 or b.legs or b.pending or b.stopped or b.liquidated:
                    continue
                o = choose(b.spec, t, S)
                if not o or not all(t in M(o[k][1]) for k in "CP"):
                    continue
                size = 1.0
                if sentinel:
                    if gate["locked"] or gate["watch"] >= 2:
                        gate["log"].append({"t": t, "text": f"blocked {b.spec['name']} entry: "
                                                            + ("risk locked" if gate["locked"] else f"health {h['health']:.0f} for 2 bars")})
                        continue
                    new = [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -1.0, "last": marks[o[k][1]][t]} for k in "CP"]
                    base = scenario_pnl(joint_now, S, t) if joint_now else [0.0] * len(SCEN)
                    unit = scenario_pnl(new, S, t)
                    size = 0.0
                    for s in [x / 10 for x in range(10, 0, -1)]:
                        if -min(bb + s * u for bb, u in zip(base, unit)) <= BUDGET:
                            size = s; break
                    worst = -min(bb + u for bb, u in zip(base, unit))
                    if size < 1.0:
                        gate["log"].append({"t": t, "text": f"pre-order check on {b.spec['name']}: 1.0 BTC would take joint stress "
                                                            f"to ${worst:,.0f} > budget ${BUDGET:,.0f}; "
                                                            + (f"allowed {size:.1f} BTC" if size else "blocked")})
                    if size == 0:
                        continue
                    joint_now = joint_now + [dict(L, qty=-size) for L in new]
                b.pending = (o, size)
            eq_total = sum(b.equity(marks, t) for b in bots)
            stress = -min(scenario_pnl([L for b in bots for L in b.legs], S, t)) if any(b.legs for b in bots) else 0.0
            row[pname] = {"equity": round(eq_total, 1), "stress": round(stress, 1),
                          "bots": [{"equity": round(b.equity(marks, t), 1), "legs": len(b.legs),
                                    "state": "liquidated" if b.liquidated else "stopped" if b.stopped else "running"} for b in bots]}
        row["locked"] = gate["locked"]
        timeline.append(row)
    total0 = SLEEVE * len(BOTS)
    summ = {}
    for p in paths:
        eqs = [r[p]["equity"] for r in timeline]; peak, mdd = total0, 0.0
        for e in eqs:
            peak = max(peak, e); mdd = min(mdd, e / peak - 1)
        summ[p] = {"final": eqs[-1], "pnl_pct": round(eqs[-1] / total0 - 1, 4), "max_drawdown": round(mdd, 4),
                   "peak_stress": max(r[p]["stress"] for r in timeline)}
    logs = {p: sorted([l for b in bots for l in b.log], key=lambda x: x["t"]) for p, bots in paths.items()}
    logs["C_sentinel"] = sorted(logs["C_sentinel"] + gate["log"], key=lambda x: x["t"])
    res = {"window": window, "timeline": timeline, "summary": summ, "logs": logs, "budget": BUDGET, "equity0": total0,
           "bots": [b["name"] for b in BOTS], "policy": __doc__.split("Frozen policy")[1],
           "calibration": {"fit": [all_t[fit.start], all_t[fit.stop - 1]], "calib": [all_t[calib.start], all_t[calib.stop - 1]]},
           "data": manifest()}
    Path(out).write_text(json.dumps(res))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", default="2026-11-28:2026-12-09")
    ap.add_argument("--out", default=str(HERE / "data" / "replay_crash.json"))
    a = ap.parse_args()
    res = run(a.window, a.out)
    print(json.dumps(res["summary"], indent=1))
    for p in ("C_sentinel", "B_stops"):
        for l in res["logs"][p]:
            print(time.strftime("%d %b %H:%M UTC", time.gmtime(l["t"])), p, "|", l["text"])


if __name__ == "__main__":
    main()
