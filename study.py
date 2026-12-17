"""Robustness study: every weekly window the historical Delta option data supports, under one frozen policy.

    .venv/bin/python study.py            # writes data/study.json and STUDY.md

Pre-registration (written before any of these windows were run; only the 28 Nov-9 Dec crash had been seen):
  * windows   : consecutive, non-overlapping 7-day windows from 17 Sep 2026 (first week with listed expiries for both
                bots) to 10 Dec 2026. Every window is reported. Each starts flat with $40,000.
  * bots      : as replay2.py (Straddle 3d ATM 1 BTC; Strangle 7d +/-5% 1 BTC), entries at the 12:00 UTC bar close.
  * execution : every order decided at bar t fills at bar t+DELAY (default 1) at Delta's hourly MARK close, paying
                COST (default 1.5%) of the mark. Same rule for entries and stop exits, on every path. A modeled
                margin call (equity < 50% of 10%-of-spot IM) closes at once with 3x cost. Settlement at MARK:BTCUSD.
  * policies  : A unmanaged; B 10% trailing stop per bot; C = B + Sentinel (pre-order joint stress gate with a
                $3,000 budget under spot +/-5% x IV +10 pts; health < 70 for 2 bars holds entries; health < 40 locks
                new risk until a manual re-arm, which never happens inside a window). Ablations and simple
                threshold baselines are listed in POLICIES. Thresholds were not tuned on any of these windows.
  * regimes   : labelled by fixed rules on the BTC path (see regime()), not by eye.
"""
import argparse
import calendar
import json
import math
import random
import time
from pathlib import Path

import numpy as np

from health import MarketHealth
from marketdata import candles, manifest
from replay2 import BOTS, BUDGET, HOUR, SCEN, SLEEVE, bs, implied_vol

HERE = Path(__file__).parent
DAY = 86400
ALL3 = ("vol_ratio", "shock", "changepoint")
POLICIES = {
    "A_unmanaged":    dict(stops=False),
    "B_stops":        dict(stops=True),
    "C_sentinel":     dict(stops=True, gate=True, health=ALL3),
    "C_gate_only":    dict(stops=True, gate=True),
    "C_health_only":  dict(stops=True, health=ALL3),
    "H_vol_ratio":    dict(stops=True, health=("vol_ratio",)),
    "H_shock":        dict(stops=True, health=("shock",)),
    "H_changepoint":  dict(stops=True, health=("changepoint",)),
    "T_vol_level":    dict(stops=True, volthr=True),    # simple rule: 24h realised vol percentile, same 5%/1% budget
    "T_drawdown":     dict(stops=True, ddthr=0.05),     # simple rule: lock new entries after a 5% account drawdown
}


def ts(d):
    return calendar.timegm(time.strptime(d, "%Y-%m-%d"))


def parse_t(s):
    return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))


class Market:
    """All frozen data, loaded once. `mutate` perturbs every observation after a cut-off (look-ahead test)."""

    def __init__(self, end):
        self.und = candles("MARK:BTCUSD", ts("2026-04-01"), end)
        cat = json.loads((HERE / "data" / "expired_options.json").read_text())
        cat += json.loads((HERE / "data" / "live_options.json").read_text())["products"]
        self.opts = [dict(o, settle=parse_t(o["settlement_time"]), launch=parse_t(o["launch_time"])) for o in cat]
        self.marks = {}
        self.mut = None

    def mark(self, sym):
        if sym not in self.marks:
            o = next(o for o in self.opts if o["symbol"] == sym)
            self.marks[sym] = candles("MARK:" + sym, max(o["launch"], ts("2026-08-01")), o["settle"] + 2 * HOUR)
        m = self.marks[sym]
        if self.mut:
            cut, rng = self.mut
            return {t: (v * rng[(sym, t)] if t > cut else v) for t, v in m.items()}
        return m

    def mutate(self, cut, seed):
        r = random.Random(seed)
        self.mut = (cut, _Noise(r))
        self.und_true = self.und
        self.und = {t: (v * (1 + r.uniform(-.08, .08)) if t > cut else v) for t, v in self.und.items()}


class _Noise(dict):
    def __init__(self, r):
        super().__init__(); self.r = r

    def __missing__(self, k):
        self[k] = 1 + self.r.uniform(-.5, .5); return self[k]


def regime(path):
    """Fixed labelling rules on the window's hourly BTC marks."""
    p = np.array(path); r = p[-1] / p[0] - 1
    dd = float(np.min(p / np.maximum.accumulate(p) - 1)); ru = float(np.max(p / np.minimum.accumulate(p) - 1))
    vol = float(np.std(np.diff(np.log(p))) * math.sqrt(24 * 365))
    lab = []
    if r <= -0.10 or dd <= -0.12: lab.append("severe decline")
    elif r <= -0.03: lab.append("moderate decline")
    if r >= 0.05: lab.append("rally")
    if dd <= -0.06 and r > dd / 2: lab.append("drop then recovery")
    if ru >= 0.06 and r < ru / 2 - 0.03: lab.append("rally then reversal")
    if abs(r) < 0.03 and dd > -0.05 and ru < 0.05: lab.append("sideways")
    return {"ret": round(r, 4), "max_dd": round(dd, 4), "max_rally": round(ru, 4), "vol_ann": round(vol, 3), "labels": lab}


def scen_pnl(legs, S, t):
    out = []
    for dS, dv in SCEN:
        c = 0.0
        for L in legs:
            T = (L["settle"] - t) / (365 * DAY)
            iv = implied_vol(L["last"], S, L["K"], T, L["kind"])
            c += L["qty"] * (bs(S * (1 + dS), L["K"], T, iv + dv, L["kind"]) - bs(S, L["K"], T, iv, L["kind"]))
        out.append(c)
    return out


def greeks(legs, S, t):
    """Position delta (BTC) and vega ($ per +1 vol point), from IVs implied by the current marks."""
    dl = vg = 0.0
    for L in legs:
        T = max((L["settle"] - t) / (365 * DAY), 1e-6)
        iv = implied_vol(L["last"], S, L["K"], T, L["kind"])
        d1 = (math.log(S / L["K"]) + .5 * iv * iv * T) / (iv * math.sqrt(T))
        nd = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
        dl += L["qty"] * ((0.5 * (1 + math.erf(d1 / math.sqrt(2)))) - (1 if L["kind"] == "P" else 0))
        vg += L["qty"] * S * nd * math.sqrt(T) * 0.01
    return {"delta": round(dl, 3), "vega": round(vg, 1)}


_ENGINES = {}


def _engine(mk):
    """One Trade Quality Engine per market data object (a mutated copy gets its own)."""
    from tqe import Engine
    hit = _ENGINES.get(id(mk.und))
    if hit is None or hit[0] is not mk.und:      # keep a reference so a recycled id can never return a stale engine
        hit = _ENGINES[id(mk.und)] = (mk.und, Engine(mk.und))
    return hit[1]


def simulate(mk, t0, t1, pol, cost=0.015, delay=1, sig_lag=0, rearm="manual", override=None, health_cache=None, detail=False):
    """One path through one window. Returns timeline, decisions, interventions and final equity."""
    override = override or {}
    und = mk.und
    all_t = sorted(t for t in und if t <= t1 + 2 * DAY); idx = {t: i for i, t in enumerate(all_t)}
    times = [t for t in all_t if t0 <= t <= t1]; i0 = idx[times[0]]
    closes = np.array([und[t] for t in all_t])
    fit, calib = slice(i0 - 90 * 24, i0 - 30 * 24), slice(i0 - 30 * 24, i0)
    feats = pol.get("health")
    mh = None
    if feats:
        key = (t0, feats, id(mk.und))
        if health_cache is not None and key in health_cache:
            mh = health_cache[key]
        else:
            cls = type("MH", (MarketHealth,), {"FEATS": feats})
            mh = cls(closes, fit, calib)
            if health_cache is not None:
                health_cache[key] = mh
    if pol.get("volthr"):
        r = np.diff(np.log(closes), prepend=np.log(closes[0]))
        rv = np.array([np.std(r[max(0, i - 23):i + 1]) for i in range(len(r))])
        ref = np.sort(rv[calib])
    bots = [dict(spec=b, cash=SLEEVE, legs=[], peak=SLEEVE, stopped=False, liq=False, pend_entry=None, pend_exit=None)
            for b in BOTS]
    st = dict(locked=False, watch=0, good=0, peak=2 * SLEEVE)
    decisions, interventions, timeline, tqe_log = [], [], [], []
    stale = 0

    def choose(spec, t, S):
        by = {}
        for o in mk.opts:
            if o["settle"] - t >= spec["min"] * HOUR and o["launch"] <= t:
                by.setdefault(o["settle"], {}).setdefault(o["contract_type"][0].upper(), {})[float(o["strike_price"])] = o["symbol"]
        by = {s: v for s, v in by.items() if "C" in v and "P" in v}
        if not by:
            return None
        settle = min(by, key=lambda s: abs(s - t - spec["tenor"] * HOUR))
        kc = min(by[settle]["C"], key=lambda k: abs(k - S * (1 + spec["otm"])))
        kp = min(by[settle]["P"], key=lambda k: abs(k - S * (1 - spec["otm"])))
        return {"settle": settle, "C": (kc, by[settle]["C"][kc]), "P": (kp, by[settle]["P"][kp])}

    def equity(b, t):
        return b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"])

    for t in times:
        S, i = und[t], idx[t]
        hour = time.gmtime(t).tm_hour
        sig = None
        if mh:
            sig = mh.at(i - sig_lag)
        elif pol.get("volthr"):
            x = rv[i - sig_lag]; p = (np.searchsorted(ref, x, "left") + np.searchsorted(ref, x, "right")) / 2 / len(ref)
            sig = {"health": float(np.interp(p, [0, .95, .99, 1], [100, 70, 40, 0])), "p": float(p), "top": "realised_vol", "parts": {}}
        if sig:
            st["watch"] = st["watch"] + 1 if sig["health"] < 70 else 0
            st["good"] = st["good"] + 1 if sig["health"] >= 75 else 0
            if sig["health"] < 40 and not st["locked"]:
                st["locked"] = True
                interventions.append({"t": t, "kind": "lock", "health": sig["health"], "p": sig["p"], "driver": sig["top"],
                                      "parts": sig["parts"], "text": f"health {sig['health']:.0f}: new risk locked until trader re-arms"})
            elif st["locked"] and rearm == "auto24" and st["good"] >= 24:
                st["locked"] = False
        for b in bots:
            for L in list(b["legs"]):
                if t >= L["settle"]:
                    Ss = und.get(L["settle"], S)
                    b["cash"] += L["qty"] * (max(0, Ss - L["K"]) if L["kind"] == "C" else max(0, L["K"] - Ss))
                    b["legs"].remove(L)
            for L in b["legs"]:
                m = mk.mark(L["sym"]).get(t)
                if m is None:
                    stale += 1
                else:
                    L["last"] = m
            if b["pend_exit"] and t >= b["pend_exit"]:
                for L in b["legs"]:
                    b["cash"] += L["qty"] * L["last"] * (1 + cost)
                b["legs"] = []; b["pend_exit"] = None
            if b["pend_entry"] and t >= b["pend_entry"][0]:
                _, o, size = b["pend_entry"]; b["pend_entry"] = None
                ms = {k: mk.mark(o[k][1]).get(t) for k in "CP"}
                if all(ms.values()):
                    for k in "CP":
                        b["legs"].append({"sym": o[k][1], "kind": k, "K": o[k][0], "settle": o["settle"], "qty": -size, "last": ms[k]})
                        b["cash"] += size * ms[k] * (1 - cost)
            eq = equity(b, t)
            b["peak"] = max(b["peak"], eq)
            # v2 option (16 Dec): the stop distance scales with the position, so 0.6 BTC stops at the same BTC move as 1 BTC
            floor = (b["peak"] - 0.1 * b["peak"] * max(abs(L["qty"]) for L in b["legs"])
                     if pol.get("stop_scaled") and b["legs"] else 0.9 * b["peak"])
            if pol["stops"] and b["legs"] and not b["stopped"] and eq < floor:
                b["stopped"] = True; b["pend_exit"] = t + delay * HOUR
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "stop", "equity": round(eq, 2)})
            im = 0.10 * S * sum(abs(L["qty"]) for L in b["legs"])
            if b["legs"] and eq < 0.5 * im:
                for L in b["legs"]:
                    b["cash"] += L["qty"] * L["last"] * (1 + 3 * cost)
                b["legs"] = []; b["liq"] = True; b["pend_exit"] = None
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "margin_call"})
        tot = sum(equity(b, t) for b in bots)
        st["peak"] = max(st["peak"], tot)
        if pol.get("ddthr") and not st["locked"] and tot < (1 - pol["ddthr"]) * st["peak"]:
            st["locked"] = True
            interventions.append({"t": t, "kind": "lock", "text": f"account drawdown {tot / st['peak'] - 1:.1%}: new risk locked"})
        if hour == 12 and pol.get("fair") and pol.get("gate") and not override:
            # v2 option (16 Dec): bots asking at the same bar share the budget with one common scale, so the result
            # does not depend on which bot is checked first
            joint = [L for b in bots for L in b["legs"]]
            asks = []
            for b in bots:
                if b["legs"] or b["pend_entry"] or b["stopped"] or b["liq"]:
                    continue
                o = choose(b["spec"], t, S)
                if not o or not all(mk.mark(o[k][1]).get(t) for k in "CP"):
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "no_listing"})
                    continue
                if pol.get("rand_skip") and not st["locked"] and not (sig and st["watch"] >= 2):
                    # evaluation control only (16 Dec): skip at random with v3's skip rate, to test whether v3's
                    # selection matters or it merely trades less
                    seed, prob = pol["rand_skip"]
                    if random.Random(f"{seed}-{t}-{b['spec']['name']}").random() < prob:
                        decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": 0.0})
                        continue
                if pol.get("tqe") and not st["locked"] and not (sig and st["watch"] >= 2):
                    # v3 option (16 Dec): Trade Quality Engine, is the premium worth the risk? (tqe.py, pre-registered)
                    q = _engine(mk).assess(t, S, tuple((k, o[k][0], mk.mark(o[k][1])[t]) for k in "CP"), o["settle"])
                    tqe_log.append(dict(q, bot=b["spec"]["name"]))
                    if q["decision"] == "SKIP":
                        interventions.append({"t": t, "kind": "quality", "bot": b["spec"]["name"], "requested": 1.0,
                                              "allowed": 0.0, "text": q["reason"], "tqe": q})
                        decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": 0.0})
                        continue
                asks.append((b, o))
            if asks:
                why, size, worst = None, 1.0, None
                if st["locked"]:
                    size, why = 0.0, "risk locked"
                elif sig and st["watch"] >= 2:
                    size, why = 0.0, f"health {sig['health']:.0f} below 70 for 2+ bars"
                else:
                    base = scen_pnl(joint, S, t) if joint else [0.0] * len(SCEN)
                    unit = [0.0] * len(SCEN)
                    for b, o in asks:
                        u = scen_pnl([{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -1.0,
                                       "last": mk.mark(o[k][1])[t]} for k in "CP"], S, t)
                        unit = [x + y for x, y in zip(unit, u)]
                    worst = -min(x + u for x, u in zip(base, unit))
                    size = 0.0
                    for s_ in [x / 10 for x in range(10, 0, -1)]:
                        if -min(x + s_ * u for x, u in zip(base, unit)) <= BUDGET:
                            size = s_; break
                    if size < 1.0:
                        why = f"joint stress with all requests at 1.0 BTC ${worst:,.0f} > budget ${BUDGET:,.0f} (shared pro rata)"
                for b, o in asks:
                    if why:
                        interventions.append({"t": t, "kind": "entry", "bot": b["spec"]["name"], "requested": 1.0, "allowed": size,
                                              "health": sig["health"] if sig else None, "p": sig["p"] if sig else None,
                                              "driver": sig["top"] if sig else None, "parts": sig["parts"] if sig else None,
                                              "projected_stress": worst, "budget": BUDGET, "text": why, "scen": None})
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": size})
                    if size > 0:
                        b["pend_entry"] = (t + delay * HOUR, o, size)
        elif hour == 12:
            joint = [L for b in bots for L in b["legs"]]
            for b in bots:
                if b["legs"] or b["pend_entry"] or b["stopped"] or b["liq"]:
                    continue
                o = choose(b["spec"], t, S)
                if not o or not all(mk.mark(o[k][1]).get(t) for k in "CP"):
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "no_listing"})
                    continue
                key = (t, b["spec"]["name"]); size, why, worst, sv = pol.get("size", 1.0), None, None, None
                if pol.get("voltarget"):
                    # evaluation baseline only (16 Dec): size = reference vol / trailing 7-day realised vol, in 0.1 steps
                    rr = np.diff(np.log(closes[i - 168:i + 1]))
                    size = max(0.1, min(1.0, math.floor(10 * pol["voltarget"] / math.sqrt(float((rr ** 2).mean()) * 8760)) / 10))
                if pol.get("leak") and und.get(t + HOUR, S) < S:        # deliberately cheats: test-power control only
                    decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": 0.0}); continue
                if key in override:
                    size = override[key]
                else:
                    if st["locked"]:
                        size, why = 0.0, "risk locked"
                    elif sig and st["watch"] >= 2:
                        size, why = 0.0, f"health {sig['health']:.0f} below 70 for 2+ bars"
                    elif pol.get("gate"):
                        new = [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -1.0, "last": mk.mark(o[k][1])[t]} for k in "CP"]
                        base = scen_pnl(joint, S, t) if joint else [0.0] * len(SCEN)
                        unit = scen_pnl(new, S, t)
                        sv = {"scenarios": SCEN, "base": base, "unit": unit, "reserved_legs": len(joint)}   # audit only
                        worst = -min(x + u for x, u in zip(base, unit))
                        size = 0.0
                        for s in [x / 10 for x in range(10, 0, -1)]:
                            if -min(x + s * u for x, u in zip(base, unit)) <= BUDGET:
                                size = s; break
                        if size < 1.0:
                            why = f"joint stress with 1.0 BTC ${worst:,.0f} > budget ${BUDGET:,.0f}"
                    if why:
                        interventions.append({"t": t, "kind": "entry", "bot": b["spec"]["name"], "requested": 1.0, "allowed": size,
                                              "health": sig["health"] if sig else None, "p": sig["p"] if sig else None,
                                              "driver": sig["top"] if sig else None, "parts": sig["parts"] if sig else None,
                                              "projected_stress": worst, "budget": BUDGET, "text": why, "scen": sv})
                decisions.append({"t": t, "bot": b["spec"]["name"], "action": "enter", "size": size})
                if size > 0:
                    b["pend_entry"] = (t + delay * HOUR, o, size)
                    joint = joint + [{"kind": k, "K": o[k][0], "settle": o["settle"], "qty": -size, "last": mk.mark(o[k][1])[t]} for k in "CP"]
        stress = -min(scen_pnl([L for b in bots for L in b["legs"]], S, t)) if any(b["legs"] for b in bots) else 0.0
        row = {"t": t, "S": S, "equity": round(tot, 2), "stress": round(stress, 1), "health": sig["health"] if sig else None,
               "locked": st["locked"]}
        if detail:
            row["sig"] = sig
            row["bots"] = []
            for b in bots:
                g = greeks(b["legs"], S, t)
                row["bots"].append({"name": b["spec"]["name"], "equity": round(equity(b, t), 2),
                                    "state": "liquidated" if b["liq"] else "stopped" if b["stopped"] else "running" if b["legs"] else "flat",
                                    "stress": round(-min(scen_pnl(b["legs"], S, t)), 1) if b["legs"] else 0.0, **g,
                                    "legs": [{k: L[k] for k in ("sym", "kind", "K", "settle", "qty", "last")} for L in b["legs"]]})
        timeline.append(row)
    eqs = np.array([r["equity"] for r in timeline]); total0 = 2 * SLEEVE
    peak = np.maximum.accumulate(np.concatenate([[total0], eqs]))[1:]
    daily = [eqs[k] / (eqs[k - 24] if k >= 24 else total0) - 1 for k in range(23, len(eqs), 24)]
    worst24 = min(eqs[k] / (eqs[k - 24] if k >= 24 else total0) - 1 for k in range(len(eqs)))
    return {"final": float(eqs[-1]), "pnl": float(eqs[-1] / total0 - 1), "mdd": float(np.min(eqs / peak - 1)),
            "worst24h": float(worst24), "daily": [float(x) for x in daily], "peak_stress": float(max(r["stress"] for r in timeline)),
            "locked_hours": sum(1 for r in timeline if r["locked"]), "decisions": decisions, "interventions": interventions,
            "stale_marks": stale, "timeline": timeline, "tqe_log": tqe_log}


def windows():
    out, s = [], ts("2026-09-17")
    while s + 7 * DAY <= ts("2026-12-10") + 1:
        out.append((s, s + 7 * DAY)); s += 7 * DAY
    return out


def es(x, q):
    x = np.sort(np.array(x)); k = max(1, int(math.floor(len(x) * q)))
    return float(x[:k].mean())


def mutation_test(W):
    """Changing every observation after `cut` must not change any decision, health value or equity at or before
    `cut`. A deliberately leaky control policy (peeks one bar ahead) must fail, proving the test can detect leaks."""
    pols = {n: POLICIES[n] for n in ("B_stops", "C_sentinel", "T_vol_level", "T_drawdown")}
    pols["LEAK_control"] = dict(stops=True, leak=True)
    base = Market(int(time.time()))
    res = {n: {"cases": 0, "past_identical": 0, "future_changed": 0} for n in pols}
    for t0, t1 in W:
        for cut in (t0 + DAY + 12 * HOUR, t0 + 2 * DAY + 12 * HOUR, t0 + 4 * DAY + 12 * HOUR):
            for seed in (1, 2, 3):
                mk = Market(int(time.time())); mk.mutate(cut, seed)
                for n, pol in pols.items():
                    a = simulate(base, t0, t1, pol); b = simulate(mk, t0, t1, pol)
                    past = lambda r: ([d for d in r["decisions"] if d["t"] <= cut],
                                      [(x["equity"], x["health"], x["locked"]) for x in r["timeline"] if x["t"] <= cut])
                    fut = lambda r: [x["equity"] for x in r["timeline"] if x["t"] > cut]
                    res[n]["cases"] += 1
                    res[n]["past_identical"] += past(a) == past(b)
                    res[n]["future_changed"] += fut(a) != fut(b)
    return res


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--quick", action="store_true"); a = ap.parse_args()
    mk = Market(int(time.time())); hc = {}
    W = windows()[:2] if a.quick else windows()
    rows = []
    for t0, t1 in W:
        lab = regime([mk.und[t] for t in sorted(mk.und) if t0 <= t <= t1])
        row = {"t0": t0, "t1": t1, "regime": lab, "policies": {}, "sensitivity": {}}
        for name, pol in POLICIES.items():
            r = simulate(mk, t0, t1, pol, health_cache=hc)
            if name in ("C_sentinel", "C_gate_only", "C_health_only", "T_vol_level", "T_drawdown"):
                for iv in r["interventions"]:                      # counterfactual: this one decision let through
                    if iv["kind"] != "entry":
                        continue
                    cf = simulate(mk, t0, t1, pol, override={(iv["t"], iv["bot"]): iv["requested"]}, health_cache=hc)
                    iv["cf_final"] = cf["final"]; iv["actual_final"] = r["final"]; iv["net_benefit"] = r["final"] - cf["final"]
            r.pop("timeline") if name not in ("A_unmanaged", "B_stops", "C_sentinel") else None
            row["policies"][name] = r
        for label, kw in {"cost_x2": dict(cost=0.03), "cost_x3": dict(cost=0.045), "fill_delay_2h": dict(delay=2),
                          "signal_lag_1h": dict(sig_lag=1), "auto_rearm_24h": dict(rearm="auto24")}.items():
            row["sensitivity"][label] = {n: {k: v for k, v in simulate(mk, t0, t1, POLICIES[n], health_cache=hc, **kw).items()
                                             if k in ("final", "pnl", "mdd", "worst24h", "locked_hours")}
                                         for n in ("A_unmanaged", "B_stops", "C_sentinel")}
        rows.append(row)
        c, b = row["policies"]["C_sentinel"], row["policies"]["B_stops"]
        print(time.strftime("%d %b", time.gmtime(t0)), lab["labels"], f"ret {lab['ret']:+.1%}",
              f"A {row['policies']['A_unmanaged']['pnl']:+.1%} B {b['pnl']:+.1%} C {c['pnl']:+.1%}", flush=True)
    mut = mutation_test(W[:3] if not a.quick else W[:1])
    out = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "policies": POLICIES, "budget": BUDGET,
           "windows": rows, "mutation_test": mut, "preregistration": __doc__, "n_raw_files": len(manifest())}
    (HERE / "data" / ("study_quick.json" if a.quick else "study.json")).write_text(json.dumps(out))
    print(json.dumps(mut, indent=1))


if __name__ == "__main__":
    main()
