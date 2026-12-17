"""Sentinel portfolio supervisor: cross-bot risk coordination and continuous stress supervision.

EXPERIMENTAL and PAPER ONLY. New on 17 Dec 2026. It has no historical performance validation, and it never changes
frozen v3 (tqe.py), the forward test or any study output. Nothing here sends an order anywhere.

What it computes, for a book of option legs and BTCUSD perpetual positions held by several bots:
  - every position repriced (Black-Scholes at each leg's own implied vol, the same pricing v2/v3 use for admission)
    at the current market state chosen by the user (BTC move, IV change, hours passed);
  - stress = the largest loss over a scenario set: by default v3's admission pair (BTC -5% and +5%, each with
    IV +10 points), or the user's own shock sizes, or the expanded 9 x 5 grid;
  - standalone stress per bot, combined stress, each bot's share of the loss in the worst scenario;
  - a new order from one bot: the largest size (in 0.001 BTC contracts) that keeps stress within budget, and
    alternatives (smaller size, keep the book, make room by reducing other positions);
  - when the book is already over budget: reduce-only proposals that restore the budget. The optimiser closes the
    fewest contracts first, then the cheapest; every candidate is re-checked by repricing the whole remaining book.

Repricing is exact per leg, and a position's P&L is its quantity times the per-unit P&L, so the portfolio's P&L in a
scenario is a sum over legs. That is why a reduction can be checked for every scenario at once (and why a hedge
whose reduction raises stress is caught: the sign of its contribution is kept).

The scenario set is finite. The worst tested scenario is not a guaranteed maximum loss: a short call has no upper
loss limit, and markets can move more than any grid tests.
"""
from __future__ import annotations

import math
import time

import numpy as np
from scipy.optimize import linprog

YEAR_S = 365 * 86400
INC = 0.001                      # BTC per contract: Delta India BTC options and the BTCUSD perpetual
IV_FLOOR = 0.01
ADMISSION = [(-0.05, 0.10), (0.05, 0.10)]          # v2/v3 admission scenarios (replay2.SCEN)
GRID_S = [-0.20, -0.15, -0.10, -0.05, 0.0, 0.05, 0.10, 0.15, 0.20]
GRID_V = [-0.10, 0.0, 0.10, 0.20, 0.40]
ASSUMED_SPREAD = 0.015           # the study's assumed cost (1.5% of premium) when no bid/ask was recorded
OPT_TAKER, OPT_PREM = 0.0001, 0.035                 # Delta India option fee fields (delta_case.FALLBACK, read 16 Dec)
PERP_TAKER = 0.0005              # ASSUMPTION: perpetual taker fee 0.05% of notional (not read from the API)
HEDGE_MAX = 5.0                  # largest BTCUSD perpetual hedge the supervisor will suggest, in BTC
WING_WIDTHS = (0.05, 0.03, 0.015)  # protective-wing distances tried, widest (cheapest) first, as a share of the sold strike
MAX_POS, MAX_QTY, MAX_BUDGET = 16, 50.0, 1e7


class Invalid(ValueError):
    pass


# ---- pricing ------------------------------------------------------------------------------------------------------
def _ncdf(x):
    """Standard normal CDF for one float, via erfc: the same value scipy's normal CDF gives (max difference about
    2e-16 over -9..9), without scipy's per-call array overhead, which was 90% of a pre-trade check's time."""
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def bs(S, K, T, v, kind):
    if T <= 0:
        return max(0.0, S - K) if kind == "C" else max(0.0, K - S)
    v = max(v, 1e-3)
    d1 = (math.log(S / K) + 0.5 * v * v * T) / (v * math.sqrt(T))
    d2 = d1 - v * math.sqrt(T)
    return S * _ncdf(d1) - K * _ncdf(d2) if kind == "C" else K * _ncdf(-d2) - S * _ncdf(-d1)


def solve_iv(price, S, K, T, kind):
    """(iv, None) or (None, reason). Never substitutes a value silently."""
    intrinsic = max(0.0, S - K) if kind == "C" else max(0.0, K - S)
    if T <= 0:
        return None, "expired"
    if price is None or price <= 0:
        return None, "no mark price"
    if price <= intrinsic + 1e-6:
        return None, f"mark {price:,.2f} is at or below intrinsic value {intrinsic:,.2f}"
    lo, hi = 0.01, 6.0
    if bs(S, K, T, hi, kind) < price:
        return None, "mark above the price at 600% IV"
    for _ in range(80):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if bs(S, K, T, m, kind) < price else (lo, m)
    return (lo + hi) / 2, None


def delta(S, K, T, v, kind):
    if T <= 0:
        return (1.0 if S > K else 0.0) if kind == "C" else (-1.0 if S < K else 0.0)
    d1 = (math.log(S / K) + 0.5 * v * v * T) / (v * math.sqrt(T))
    return _ncdf(d1) if kind == "C" else _ncdf(d1) - 1.0


# ---- inputs -------------------------------------------------------------------------------------------------------
def _num(x, name, lo, hi):
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise Invalid(f"{name} must be a number")
    if not math.isfinite(v) or v < lo or v > hi:
        raise Invalid(f"{name} must be between {lo:g} and {hi:g}")
    return v


def clean_positions(raw, cap=MAX_POS):
    if not isinstance(raw, list) or len(raw) > cap:
        raise Invalid(f"positions must be a list of at most {cap}")
    out = []
    for i, p in enumerate(raw):
        if not isinstance(p, dict):
            raise Invalid("each position must be an object")
        typ = p.get("type", "option")
        q = {"id": str(p.get("id", i))[:40], "bot": str(p.get("bot", "manual"))[:40], "type": typ,
             "qty": round(_num(p.get("qty"), "qty", -MAX_QTY, MAX_QTY) / INC) * INC,
             "reducible": bool(p.get("reducible", True)), "sym": str(p.get("sym", ""))[:40]}
        if typ == "option":
            if p.get("kind") not in ("C", "P"):
                raise Invalid("option kind must be C or P")
            q.update(kind=p["kind"], K=_num(p.get("K"), "strike", 1, 1e7), settle=int(_num(p.get("settle"), "settle", 1e9, 4e9)),
                     mark=_num(p.get("mark"), "mark", 0, 1e7),
                     bid=None if p.get("bid") in (None, "") else _num(p["bid"], "bid", 0, 1e7),
                     ask=None if p.get("ask") in (None, "") else _num(p["ask"], "ask", 0, 1e7))
        elif typ == "perp":
            q.update(entry=None if p.get("entry") in (None, "") else _num(p["entry"], "entry", 1, 1e7))
        else:
            raise Invalid("position type must be option or perp")
        out.append(q)
    return out


class Book:
    """Positions at a snapshot (S0, t0), moved to the user's current market state."""

    def __init__(self, positions, S0, t0, move=0.0, iv_pts=0.0, hours=0.0, cap=MAX_POS):
        self.S0, self.t0 = _num(S0, "spot", 1, 1e7), int(_num(t0, "time", 1e9, 4e9))
        self.move = _num(move, "BTC move", -0.5, 0.5)
        self.iv_shift = _num(iv_pts, "IV change", -50, 100) / 100
        self.hours = _num(hours, "hours passed", 0, 24 * 30)
        self.S, self.t = self.S0 * (1 + self.move), self.t0 + int(self.hours * 3600)
        self.pos = clean_positions(positions, cap)
        self.flags = []
        for p in self.pos:
            if p["type"] != "option":
                continue
            T0 = (p["settle"] - self.t0) / YEAR_S
            iv0, why = solve_iv(p["mark"], self.S0, p["K"], T0, p["kind"])
            if iv0 is None:
                # Degraded, never silent: v2/v3 (replay2.implied_vol) price such a leg at 30% IV. We do the same so the
                # numbers reproduce the study, and say so on every response.
                iv0 = 0.30
                self.flags.append(f"{p['sym'] or p['id']}: implied vol not solvable ({why}); priced at 30% IV, "
                                  "the study's fallback. Treat this leg's stress as approximate.")
            p["iv0"] = iv0
            p["T"] = max(0.0, (p["settle"] - self.t) / YEAR_S)
            p["iv"] = max(IV_FLOOR, iv0 + self.iv_shift)
            if p["T"] <= 0:
                self.flags.append(f"{p['sym'] or p['id']}: settled before the chosen time; held at intrinsic value.")
            p["value0"] = bs(self.S0, p["K"], T0, iv0, p["kind"])      # = mark when the IV solved; model price if degraded
            p["value"] = bs(self.S, p["K"], p["T"], p["iv"], p["kind"])
        self.q = np.array([p["qty"] for p in self.pos], dtype=float)

    def unit_pnl(self, scen):
        """U[s, i]: P&L of +1 BTC of position i in scenario s = (BTC change, IV change in vol points / 100)."""
        U = np.zeros((len(scen), len(self.pos)))
        clipped = False
        for i, p in enumerate(self.pos):
            for s, (dS, dv) in enumerate(scen):
                if p["type"] == "perp":
                    U[s, i] = self.S * dS
                elif p["T"] > 0:
                    v2 = p["iv"] + dv
                    if v2 < IV_FLOOR:
                        v2, clipped = IV_FLOOR, True
                    U[s, i] = bs(self.S * (1 + dS), p["K"], p["T"], v2, p["kind"]) - p["value"]
        return U, clipped

    def pnl_since_snapshot(self):
        tot = 0.0
        for p in self.pos:
            if p["type"] == "perp":
                tot += p["qty"] * (self.S - (p.get("entry") or self.S0))
            else:
                tot += p["qty"] * (p["value"] - p["value0"])
        return tot

    def position_delta(self, q=None):
        q = self.q if q is None else q
        d = 0.0
        for p, x in zip(self.pos, q):
            d += x * (1.0 if p["type"] == "perp" else delta(self.S, p["K"], p["T"], p["iv"], p["kind"]))
        return d

    def close_cost_per_btc(self, i, entering=False):
        """Estimated cost to close (or, entering=True, to open) 1 BTC of position i now: the distance from mark to the
        side you trade at (recorded bid/ask, or the 1.5% assumption) + Delta's option fee."""
        p = self.pos[i]
        if p["type"] == "perp":
            return self.S * PERP_TAKER, "perp: assumed 0.05% taker fee"
        price = p["value"]
        short = p["qty"] < 0
        side_px = (p["bid"] if short else p["ask"]) if entering else (p["ask"] if short else p["bid"])
        if side_px is not None and p["mark"] > 0:
            frac, basis = abs(side_px - p["mark"]) / p["mark"], "recorded bid/ask"
        else:
            frac, basis = ASSUMED_SPREAD, "assumed 1.5% (no bid/ask recorded)"
        fee = min(OPT_TAKER * self.S, OPT_PREM * price)
        return frac * price + fee, basis


def stress_of(U, q):
    pnl = U @ q
    return max(0.0, float(-pnl.min())) if len(pnl) else 0.0, pnl


def stress_set(kind, dS, dv):
    if kind == "grid":
        return [(s, v) for v in GRID_V for s in GRID_S], "expanded 9 x 5 grid"
    if kind == "custom":
        return [(-dS, dv), (dS, dv)], f"BTC -{dS:.0%} and +{dS:.0%}, each with IV {dv * 100:+.0f} pts"
    return list(ADMISSION), "v3 admission pair: BTC -5% and +5%, each with IV +10 pts"


def scen_label(sc):
    return f"BTC {sc[0]:+.0%}, IV {sc[1] * 100:+.0f} pts"


# ---- reductions ---------------------------------------------------------------------------------------------------
def _round_repair(book, U, B, q, r, cap):
    """Round reductions up to whole contracts, then close more contracts greedily until stress fits (or nothing helps)."""
    sig = np.sign(q)
    r = np.minimum(np.ceil(np.round(r / INC, 6)) * INC, cap)
    for _ in range(5000):
        st, pnl = stress_of(U, q - sig * r)
        if st <= B + 1e-6:
            return r, st
        s = int(pnl.argmin())
        # closing 1 BTC more of position i changes P&L in scenario s by -U[s, i] * sign(q_i)
        gains = np.array([-U[s, i] * sig[i] if r[i] + INC <= cap[i] + 1e-9 else 0.0 for i in range(len(q))])
        i = int(gains.argmax()) if len(gains) else 0
        if not len(gains) or gains[i] <= 0:
            return r, st
        r[i] = min(cap[i], r[i] + max(INC, math.ceil((st - B) / gains[i] / INC) * INC))
    return r, stress_of(U, q - sig * r)[0]


def optimise(book, U, B, q, cap, costs):
    """Reduce-only LP: minimise contracts closed, then cost, s.t. loss <= B in every scenario of U."""
    n = len(q)
    sig = np.sign(q)
    base = U @ q
    if n == 0 or cap.sum() <= 0:
        return None
    A = U * sig[None, :]                               # loss_s(r) = -base_s + sum_i U_si sig_i r_i <= B
    b = B + base
    bounds = [(0.0, float(c)) for c in cap]
    r1 = linprog(np.ones(n), A_ub=A, b_ub=b, bounds=bounds, method="highs")
    if not r1.success:
        return None
    tot = r1.x.sum()
    r2 = linprog(np.asarray(costs), A_ub=np.vstack([A, np.ones((1, n))]), b_ub=np.append(b, tot * (1 + 1e-7) + 1e-9),
                 bounds=bounds, method="highs")
    x = r2.x if r2.success else r1.x
    return _round_repair(book, U, B, q, np.maximum(x, 0), cap)


def _summary(book, U, Ug, q_new, name, why, costs):
    q = book.q
    st, pnl = stress_of(U, q_new)
    gst, gp = stress_of(Ug, q_new)
    red = np.abs(q - q_new)
    return {"name": name, "why": why, "qty_after": [round(float(x), 6) for x in q_new],
            "closed_btc": round(float(red.sum()), 6), "contracts_closed": int(round(red.sum() / INC)),
            "est_cost_usd": round(float((red * costs).sum()), 2), "stress_after": round(st, 2),
            "grid_worst_after": round(gst, 2), "delta_after_btc": round(book.position_delta(q_new), 4)}


def proposals(book, U, Ug, B):
    q = book.q.copy()
    n = len(q)
    costs = np.array([book.close_cost_per_btc(i)[0] for i in range(n)])
    cap = np.array([abs(q[i]) if book.pos[i]["reducible"] else 0.0 for i in range(n)])
    sig = np.sign(q)
    out = []
    opt = optimise(book, U, B, q, cap, costs)
    if opt is not None:
        r, _ = opt
        s = _summary(book, U, Ug, q - sig * r, "Optimised (fewest contracts, then cheapest)",
                     "Linear programme over every reducible position, then rounded up to whole contracts and re-checked.", costs)
        out.append(s)
    for bot in dict.fromkeys(p["bot"] for p in book.pos):
        idx = [i for i, p in enumerate(book.pos) if p["bot"] == bot and p["reducible"] and q[i] != 0]
        if not idx:
            continue
        best = None
        for k in range(0, 1001):                       # fraction of this bot's positions kept, in 0.1% steps
            f = 1 - k / 1000
            qn = q.copy()
            for i in idx:
                qn[i] = math.trunc(q[i] * f / INC) * INC
            if stress_of(U, qn)[0] <= B + 1e-6:
                best = qn
                break
        if best is not None:
            out.append(_summary(book, U, Ug, best, f"Reduce only {bot}",
                                f"The smallest cut to {bot}'s positions alone (same fraction on each leg).", costs))
        else:
            out.append(dict(_summary(book, U, Ug, np.where([i in idx for i in range(n)], 0.0, q), f"Reduce only {bot}",
                                     f"Even closing all of {bot} leaves stress over budget.", costs), infeasible=True))
    red = [i for i in range(n) if cap[i] > 0]
    for k in range(0, 1001):
        f = 1 - k / 1000
        qn = q.copy()
        for i in red:
            qn[i] = math.trunc(q[i] * f / INC) * INC
        if stress_of(U, qn)[0] <= B + 1e-6:
            out.append(_summary(book, U, Ug, qn, "Proportional cut on every position",
                                f"Every reducible position kept at {f:.1%} of its size.", costs))
            break
    st0 = stress_of(U, q)[0]
    hedges = [i for i in range(n) if cap[i] > 0 and stress_of(U, np.where(np.arange(n) == i, 0.0, q))[0] > st0 + max(5.0, 0.001 * st0)]
    for i in hedges:
        qn = q.copy(); qn[i] = 0.0
        out.append(dict(_summary(book, U, Ug, qn, f"Close only {book.pos[i]['sym'] or book.pos[i]['id']}",
                                 "Shown as a warning: closing it RAISES stress, because it gains in the worst scenario.", costs), infeasible=True))
    for s in out:
        s.setdefault("infeasible", s["stress_after"] > B + 1e-6)
    feas = [s for s in out if not s["infeasible"]]
    pick = min(feas, key=lambda s: (s["contracts_closed"], s["est_cost_usd"])) if feas else None
    return out, pick, [i for i in hedges]


# ---- the main entry point -----------------------------------------------------------------------------------------
def evaluate(req, now=None):
    """req: {positions, S0, t0, market:{move_pct, iv_pts, hours}, budget, stress:{set, dS_pct, dv_pts},
             order:{bot, qty, legs:[{kind,K,settle,mark,bid,ask,sym, side}]}, quotes_max_age_s (optional)}
    With quotes_max_age_s, a book whose snapshot is older than that fails closed: a new order is held (HOLD, 0 BTC)
    and reduce-only proposals are flagged as computed on stale prices. `now` is for tests; default: the clock."""
    if not isinstance(req, dict):
        raise Invalid("request must be a JSON object")
    for k in ("market", "stress", "order"):
        if req.get(k) not in (None, "") and not isinstance(req.get(k), dict):
            raise Invalid(f"{k} must be an object")
    m = req.get("market") or {}
    book = Book(req.get("positions") or [], req.get("S0"), req.get("t0"), _num(m.get("move_pct", 0), "BTC move %", -50, 50) / 100,
                m.get("iv_pts", 0), m.get("hours", 0))
    B = _num(req.get("budget", 3000), "risk budget", 1, MAX_BUDGET)
    sc = req.get("stress") or {}
    kind = sc.get("set", "admission")
    if kind not in ("admission", "custom", "grid"):
        raise Invalid("stress set must be admission, custom or grid")
    dS = _num(sc.get("dS_pct", 5), "stress BTC shock %", 0.5, 50) / 100
    dv = _num(sc.get("dv_pts", 10), "stress IV shock", -30, 100) / 100
    scen, scen_desc = stress_set(kind, dS, dv)
    U, clip1 = book.unit_pnl(scen)
    grid = [(s, v) for v in GRID_V for s in GRID_S]
    Ug, clip2 = book.unit_pnl(grid)
    q = book.q
    st, pnl = stress_of(U, q)
    gst, gpnl = stress_of(Ug, q)
    worst = int(pnl.argmin()) if len(pnl) else 0
    res = {"ok": True, "spot0": book.S0, "spot": round(book.S, 2), "t0": book.t0, "t": book.t, "budget": B,
           "stress_set": scen_desc, "scenarios": [scen_label(s) for s in scen], "flags": list(book.flags),
           "pnl_since_snapshot": round(book.pnl_since_snapshot(), 2), "delta_btc": round(book.position_delta(), 4),
           "stress": round(st, 2), "utilisation": round(st / B, 4), "capacity": round(B - st, 2),
           "breach": round(max(0.0, st - B), 2), "worst_scenario": scen_label(scen[worst]) if scen else None}
    if clip1 or clip2:
        res["flags"].append(f"Some scenarios push IV below {IV_FLOOR:.0%}; those legs are priced at {IV_FLOOR:.0%}.")
    # positions and contributions at the worst scenario
    rows = []
    for i, p in enumerate(book.pos):
        r = {"id": p["id"], "bot": p["bot"], "type": p["type"], "sym": p["sym"], "qty": round(float(q[i]), 6),
             "reducible": p["reducible"], "value": round(p.get("value", book.S), 2),
             "loss_in_worst": round(float(-U[worst, i] * q[i]), 2) if len(scen) else 0.0,
             "standalone_stress": round(stress_of(U[:, [i]], q[[i]])[0], 2),
             "stress_if_closed": round(stress_of(U, np.where(np.arange(len(q)) == i, 0.0, q))[0], 2)}
        if p["type"] == "option":
            r.update(kind=p["kind"], K=p["K"], settle=p["settle"], iv0=round(p["iv0"], 4), iv=round(p["iv"], 4),
                     hours_left=round(p["T"] * YEAR_S / 3600, 1))
        r["close_cost_per_btc"], r["cost_basis"] = [round(x, 2) if isinstance(x, float) else x for x in book.close_cost_per_btc(i)]
        rows.append(r)
    res["positions"] = rows
    bots = {}
    for i, p in enumerate(book.pos):
        bots.setdefault(p["bot"], []).append(i)
    by_bot = []
    for b, idx in bots.items():
        s_alone, p_alone = stress_of(U[:, idx], q[idx])
        by_bot.append({"bot": b, "standalone_stress": round(s_alone, 2),
                       "worst_alone": scen_label(scen[int(p_alone.argmin())]) if len(p_alone) else None,
                       "loss_in_combined_worst": round(float(-(U[worst, idx] * q[idx]).sum()), 2)})
    tot_loss = sum(max(0.0, x["loss_in_combined_worst"]) for x in by_bot) or 1.0
    for x in by_bot:
        x["share_of_loss"] = round(max(0.0, x["loss_in_combined_worst"]) / tot_loss, 4)
    res["bots"] = by_bot
    # each bot's signed share of the book's loss in the binding (worst) scenario; a hedge shows a negative loss, not clamped
    res["per_bot_loss"] = [{"bot": x["bot"], "loss_usd": x["loss_in_combined_worst"],
                            "share_pct": round(100 * x["loss_in_combined_worst"] / st, 1) if st > 0 else None} for x in by_bot]
    res["sum_standalone"] = round(sum(x["standalone_stress"] for x in by_bot), 2)
    res["grid"] = {"btc": GRID_S, "iv_pts": [round(v * 100) for v in GRID_V],
                   "pnl": [[round(float(gpnl[j * len(GRID_S) + k]), 2) for k in range(len(GRID_S))] for j in range(len(GRID_V))],
                   "worst": round(gst, 2), "worst_scenario": scen_label(grid[int(gpnl.argmin())]) if len(gpnl) else None,
                   "unbounded_upside_loss": bool(sum(p["qty"] for p in book.pos if p["type"] == "perp" or p.get("kind") == "C") < -1e-9)}
    res["explain"] = explain(res)
    # a new order from one bot
    od = req.get("order")
    if od:
        res["order"] = admit(book, U, Ug, B, od, scen)
        res["flags"] += ["New order, " + x for x in res["order"]["flags"]]
    lim = req.get("quotes_max_age_s")
    if lim not in (None, ""):
        lim = _num(lim, "quote age limit (s)", 60, 7 * 86400)
        age = (time.time() if now is None else now) - book.t0
        res["quotes_age_s"] = round(age)
        if age > lim:
            res["flags"].append(f"Quotes are {age / 60:.0f} min old (limit {lim / 60:.0f} min): any fix below is computed "
                                "on stale prices; refresh the quotes before acting.")
            if od:
                o = res["order"]
                o["stale_quotes"] = {"age_s": round(age), "max_age_s": lim, "allowed_if_fresh": o["allowed"],
                                     "decision_if_fresh": o["decision"]}
                o["allowed"], o["decision"] = 0.0, "HOLD"
                o["why"].insert(0, f"Quotes are {age / 60:.0f} min old, over the {lim / 60:.0f}-minute limit: Sentinel holds "
                                   "new risk until prices are refreshed. Reduce-only exits stay allowed.")
                for a in o["alternatives"]:
                    if a["size"] > 0:
                        a["held"] = True
    if st > B + 1e-6:
        props, pick, hedges = proposals(book, U, Ug, B)
        res["proposals"], res["recommended"] = props, (pick["name"] if pick else None)
        res["hedges"] = [book.pos[i]["sym"] or book.pos[i]["id"] for i in hedges]
        if pick is None:
            res["explain"].append("No reduce-only proposal brings stress within budget: some positions are marked "
                                  "not reducible. Sentinel says so rather than forcing a trade.")
    return res


def explain(res):
    out = []
    B, st = res["budget"], res["stress"]
    bots = [b for b in res["bots"] if b["standalone_stress"] > 0]
    fits = [b for b in bots if b["standalone_stress"] <= B]
    if st > B and len(bots) >= 2 and len(fits) == len(bots):
        same = len({b["worst_alone"] for b in bots}) == 1
        out.append(("Each bot fits your budget on its own (" + ", ".join(f"{b['bot']} ${b['standalone_stress']:,.0f}" for b in bots)
                    + f"), but together they lose ${st:,.0f} in {res['worst_scenario']}, ${st - B:,.0f} over your ${B:,.0f} budget."
                    + (" They are hurt by the same move." if same else "")))
    elif st > B:
        out.append(f"Your book would lose ${st:,.0f} in {res['worst_scenario']}: ${st - B:,.0f} over your ${B:,.0f} budget.")
    else:
        out.append(f"Your book's stress is ${st:,.0f} ({st / B:.0%} of your ${B:,.0f} budget); ${B - st:,.0f} of room is left.")
    off = sorted([p for p in res["positions"] if p["loss_in_worst"] < -5], key=lambda p: p["loss_in_worst"])[:2]
    for p in off:
        nm = p["sym"] or p["id"]
        if p["stress_if_closed"] > st + 0.5:
            out.append(f"{nm} offsets ${-p['loss_in_worst']:,.0f} of that loss: closing it alone would raise stress to "
                       f"${p['stress_if_closed']:,.0f}. Cutting a position does not always cut risk.")
        else:
            out.append(f"{nm} gains ${-p['loss_in_worst']:,.0f} in that scenario, offsetting part of the loss.")
    if res["grid"]["worst"] > st + 0.5:
        out.append(f"Outside the stress set, the wider grid's worst tested case is {res['grid']['worst_scenario']}: "
                   f"a ${res['grid']['worst']:,.0f} loss. That is a tested scenario, not a limit on losses.")
    return out


def admit(book, U, Ug, B, od, scen):
    """A bot asks to add `qty` BTC of an entry (one or more legs). Largest size in whole contracts within budget."""
    if not isinstance(od, dict):
        raise Invalid("order must be an object")
    legs = od.get("legs") or []
    if not isinstance(legs, list) or not legs or len(legs) > 4 or not all(isinstance(L, dict) for L in legs):
        raise Invalid("order needs 1 to 4 legs, each an object")
    req = math.floor(_num(od.get("qty"), "order size", INC, MAX_QTY) / INC + 1e-9) * INC   # whole contracts, rounded down
    for L in legs:
        if _num(L.get("settle"), "settle", 1e9, 4e9) <= book.t0:
            raise Invalid("an order leg has already expired at the snapshot time")
    bot = str(od.get("bot", "bot"))[:40]
    tmp = Book([{"id": f"new{j}", "bot": bot, "type": "option", "qty": -1.0 if L.get("side", "sell") == "sell" else 1.0,
                 "kind": L.get("kind"), "K": L.get("K"), "settle": L.get("settle"), "mark": L.get("mark"),
                 "bid": L.get("bid"), "ask": L.get("ask"), "sym": L.get("sym", "")} for j, L in enumerate(legs)],
               book.S0, book.t0, book.move, book.iv_shift * 100, book.hours)
    u, _ = tmp.unit_pnl(scen)
    unit = u @ tmp.q                                     # P&L per 1 BTC of the order (sells are -1), per scenario
    base = U @ book.q
    sizes = np.arange(0, int(round(req / INC)) + 1) * INC
    loss = np.maximum(0.0, -(base[None, :] + sizes[:, None] * unit[None, :]).min(1))
    st0 = stress_of(U, book.q)[0]
    # within budget, or (book already over budget) no worse than now: an order that lowers stress is never blocked
    ok = np.where(loss <= max(B, st0) + 1e-6)[0]
    s_max = float(sizes[ok.max()]) if len(ok) else 0.0
    alone = float(max(0.0, -(req * unit).min()))
    full = float(loss[-1])
    if s_max >= req - 1e-9:
        dec = "APPROVE"
    elif s_max > 0:
        dec = "REDUCE"
    else:
        dec = "BLOCK"
    prem = sum(L["mark"] for L in tmp.pos)
    entry_cost = sum(tmp.close_cost_per_btc(i, entering=True)[0] for i in range(len(tmp.pos)))   # sell at bid, buy at ask
    res = {"bot": bot, "requested": req, "allowed": round(s_max, 3), "decision": dec,
           "stress_before": round(st0, 2), "stress_alone": round(alone, 2), "stress_full": round(full, 2),
           "stress_at_allowed": round(float(loss[ok.max()]) if len(ok) else st0, 2),
           "incremental_full": round(full - st0, 2), "premium_per_btc": round(prem, 2),
           "entry_cost_per_btc": round(entry_cost, 2), "unit_pnl": [round(float(x), 2) for x in unit],
           "flags": list(tmp.flags)}
    why = []
    if alone <= B and full > B:
        why.append(f"Alone, this order would lose ${alone:,.0f} ({scen_label(scen[int((req * unit).argmin())])}), inside your ${B:,.0f} budget. "
                   f"On top of the book you already hold (${st0:,.0f}), the combined loss would be ${full:,.0f}.")
    elif full > B:
        why.append(f"At full size this order alone would lose ${alone:,.0f}; with your book ${full:,.0f}, over your ${B:,.0f} budget.")
    else:
        why.append(f"With your book, the full order keeps stress at ${full:,.0f}, within your ${B:,.0f} budget.")
    if dec == "REDUCE":
        why.append(f"The largest size that fits is {s_max:.3f} BTC (whole 0.001 BTC contracts).")
    if dec == "BLOCK":
        why.append("No size of this order fits: the book has no room left in that scenario." if st0 <= B + 1e-6
                   else "The book is already over budget, and this order adds to the loss.")
    if full < st0 - 1e-6:
        why.append(f"This order reduces the book's stress (from ${st0:,.0f} to ${full:,.0f}): it offsets existing risk.")
    if st0 > B + 1e-6 and s_max > 0:
        why.append(f"Your book is already over budget; this size is allowed because it does not raise stress "
                   f"(${float(loss[ok.max()]):,.0f} after, ${st0:,.0f} now).")
    res["why"] = why
    alts = [{"name": "Take the full order", "size": req, "stress_after": round(full, 2), "fits": full <= B + 1e-6,
             "est_entry_cost": round(float(req * entry_cost), 2)},
            {"name": "Skip it: keep the current book", "size": 0.0, "stress_after": round(st0, 2), "fits": st0 <= B + 1e-6,
             "est_entry_cost": 0.0}]
    if 0 < s_max < req:
        alts.insert(1, {"name": "Smaller size that fits" if loss[ok.max()] <= B + 1e-6 else "Largest size that does not raise stress",
                        "size": round(s_max, 3), "stress_after": round(float(loss[ok.max()]), 2),
                        "fits": bool(loss[ok.max()] <= B + 1e-6), "est_entry_cost": round(float(s_max * entry_cost), 2)})
    if dec != "APPROVE":
        # make room: hold the full order, reduce existing positions with the same optimiser
        merged = Book([dict(p, qty=p["qty"]) for p in _raw(book)] +
                      [dict(_raw(tmp)[j], qty=_raw(tmp)[j]["qty"] * req, reducible=False) for j in range(len(tmp.pos))],
                      book.S0, book.t0, book.move, book.iv_shift * 100, book.hours, cap=MAX_POS + 4)
        Um, _ = merged.unit_pnl(scen)
        costs = np.array([merged.close_cost_per_btc(i)[0] for i in range(len(merged.pos))])
        cap = np.array([abs(merged.q[i]) if merged.pos[i]["reducible"] else 0.0 for i in range(len(merged.pos))])
        opt = optimise(merged, Um, B, merged.q.copy(), cap, costs)
        if opt is not None:
            r, st_after = opt
            if st_after <= B + 1e-6:
                cut = [{"i": i, "sym": merged.pos[i]["sym"] or merged.pos[i]["id"], "bot": merged.pos[i]["bot"], "close_btc": round(float(r[i]), 3)}
                       for i in range(len(r)) if r[i] > 1e-9]
                alts.append({"name": "Take the full order and make room by reducing other positions", "size": req,
                             "stress_after": round(st_after, 2), "fits": True, "cuts": cut,
                             "est_entry_cost": round(float(req * entry_cost + (r * costs).sum()), 2)})
        if book.pos:
            qn = book.q.copy()
            redm = np.array([p["reducible"] for p in book.pos])
            for f in np.arange(1.0, -0.0005, -0.001):
                qn = np.where(redm, np.trunc(book.q * f / INC) * INC, book.q)
                l = max(0.0, -(U @ qn + req * unit).min())
                if l <= B + 1e-6:
                    alts.append({"name": "Take the full order and cut every existing position by the same fraction",
                                 "size": req, "stress_after": round(float(l), 2), "fits": True, "kept_fraction": round(float(f), 3),
                                 "est_entry_cost": round(req * entry_cost + float((np.abs(book.q - qn) * np.array(
                                     [book.close_cost_per_btc(i)[0] for i in range(len(book.pos))])).sum()), 2)})
                    break
    if dec != "APPROVE" and len(scen):
        # hedge: keep the full order and add the smallest BTCUSD perpetual position (whole 0.001 BTC contracts) that brings
        # the worst stress-set loss within budget. A perpetual is linear, so it can only shift loss between up and down
        # moves: it helps a book whose loss is one-sided and is not offered when no size fits.
        pu = book.S * np.array([dS for dS, _ in scen], dtype=float)          # P&L of +1 BTC perpetual per scenario
        hs = np.arange(-int(round(HEDGE_MAX / INC)), int(round(HEDGE_MAX / INC)) + 1) * INC
        lh = np.maximum(0.0, -((base + req * unit)[None, :] + hs[:, None] * pu[None, :]).min(1))
        fit = np.where(lh <= B + 1e-6)[0]
        if len(fit) and np.any(pu != 0):
            j = fit[np.argmin(np.abs(hs[fit]))]
            h = float(hs[j])
            if abs(h) >= INC - 1e-12:
                side = "short" if h < 0 else "long"
                res["hedge"] = {"perp_btc": round(h, 3), "side": side, "stress_after": round(float(lh[j]), 2),
                                "est_cost": round(abs(h) * book.S * PERP_TAKER, 2)}
                alts.append({"name": f"Take the full order and hedge: {side} {abs(h):.3f} BTC of the BTCUSD perpetual",
                             "size": req, "hedge_btc": round(h, 3), "stress_after": round(float(lh[j]), 2), "fits": True,
                             "est_entry_cost": round(float(req * entry_cost + abs(h) * book.S * PERP_TAKER), 2),
                             "note": "A perpetual protects only inside the tested moves; check the wider grid after applying."})
                why.append(f"Or keep the full {req:.3f} BTC and hedge: a {side} BTCUSD perpetual of {abs(h):.3f} BTC brings "
                           f"the worst loss to ${float(lh[j]):,.0f}, within your ${B:,.0f} budget.")
    sold = [j for j, p in enumerate(tmp.pos) if p["type"] == "option" and p["qty"] < 0]
    if dec != "APPROVE" and sold and len(scen):
        # hedge with protective wings: for every option the order sells, buy the same kind further out (a strangle becomes
        # an iron condor). A wing is priced by Black-Scholes at the sold leg's own implied vol (no smile) at the nearest
        # 500 strike: a model price to check against the live ask. Widest (cheapest) wing that fits the full order first.
        best = None
        for w in WING_WIDTHS:
            wl = []
            for j in sold:
                p = tmp.pos[j]
                Kw = float(round(p["K"] * ((1 + w) if p["kind"] == "C" else (1 - w)) / 500) * 500)
                wl.append({"kind": p["kind"], "K": Kw, "settle": p["settle"], "side": "buy",
                           "mark": max(0.01, bs(book.S0, Kw, (p["settle"] - book.t0) / YEAR_S, p["iv0"], p["kind"])),
                           "sym": f"{p['kind']}-BTC-{Kw:.0f}-wing"})
            tw = Book([{"id": f"h{j}", "bot": bot, "type": "option", "qty": -1.0 if L.get("side", "sell") == "sell" else 1.0,
                        "kind": L.get("kind"), "K": L.get("K"), "settle": L.get("settle"), "mark": L.get("mark"),
                        "bid": L.get("bid"), "ask": L.get("ask"), "sym": L.get("sym", "")} for j, L in enumerate(list(legs) + wl)],
                      book.S0, book.t0, book.move, book.iv_shift * 100, book.hours, cap=MAX_POS + 8)
            uw = tw.unit_pnl(scen)[0] @ tw.q
            lw = np.maximum(0.0, -(base[None, :] + sizes[:, None] * uw[None, :]).min(1))
            okw = np.where(lw <= B + 1e-6)[0]
            sw = float(sizes[okw.max()]) if len(okw) else 0.0
            if best is None or sw > best[1] + 1e-9:
                best = (w, sw, float(lw[okw.max()]) if len(okw) else None, wl, tw)
            if sw >= req - 1e-9:
                break
        if best and best[1] > s_max + 1e-9:
            w, sw, lwv, wl, tw = best
            cost_w = sum(tw.close_cost_per_btc(i, entering=True)[0] for i in range(len(tw.pos)))
            prem_w = sum(x["mark"] for x in wl)
            buys = ", ".join(f"{sw:.3f} BTC of the {x['K']:,.0f} {'call' if x['kind'] == 'C' else 'put'}" for x in wl)
            res["hedge_wings"] = {"width_pct": round(w * 100, 1), "size": round(sw, 3), "stress_after": round(lwv, 2),
                                  "legs": [{"kind": x["kind"], "K": x["K"], "settle": x["settle"], "qty_btc": round(sw, 3),
                                            "model_price": round(x["mark"], 2)} for x in wl],
                                  "premium_paid": round(sw * prem_w, 2)}
            full = sw >= req - 1e-9
            alts.append({"name": f"{'Take the full order' if full else f'Take {sw:.3f} BTC'} and hedge: buy protective wings {w * 100:.1f}% further out",
                         "size": round(sw, 3), "stress_after": round(lwv, 2), "fits": True, "hedge_legs": res["hedge_wings"]["legs"],
                         "est_entry_cost": round(float(sw * cost_w), 2), "wing_premium": round(sw * prem_w, 2),
                         "note": f"Buys {buys}. Wing prices are Black-Scholes at the sold leg's implied vol; check the live ask."})
            why.append(f"Or hedge instead of shrinking: keep {sw:.3f} BTC and buy {buys} ({w * 100:.1f}% further out). "
                       f"The worst loss becomes ${lwv:,.0f}, within your ${B:,.0f} budget; the wings cost about "
                       f"${sw * prem_w:,.0f} of premium (model price).")
    for a in alts:
        a["remaining_budget"] = round(B - a["stress_after"], 2)
        a["incremental_stress"] = round(a["stress_after"] - st0, 2)
    res["alternatives"] = alts
    return res


def _raw(book):
    keep = ("id", "bot", "type", "qty", "reducible", "sym", "kind", "K", "settle", "mark", "bid", "ask", "entry")
    return [{k: p[k] for k in keep if k in p} for p in book.pos]


# ---- value for Delta: lifetime fees with and without Sentinel -------------------------------------------------------
def breakeven(fee_without, fee_with, months_without, months_with, traders):
    """Monthly fees per trader without / with Sentinel (from the audited replay, or the judge's own), against how long
    a trader stays active in each case (HYPOTHETICAL: this prototype measures no churn). Per trader and for `traders`."""
    fa = _num(fee_without, "monthly fees without Sentinel", 0.01, 1e7)
    fs = _num(fee_with, "monthly fees with Sentinel", 0.01, 1e7)
    la = _num(months_without, "months active without Sentinel", 0.1, 240)
    ls = _num(months_with, "months active with Sentinel", 0.1, 240)
    n = _num(traders, "traders", 1, 1e8)
    life_a, life_s = fa * la, fs * ls
    be_months = life_a / fs
    return {"lifetime_without": round(life_a, 2), "lifetime_with": round(life_s, 2),
            "foregone_while_both_active": round(max(0.0, fa - fs) * min(la, ls), 2),
            "recovered_from_extra_months": round(fs * max(0.0, ls - la), 2),
            "net_per_trader": round(life_s - life_a, 2), "net_total": round((life_s - life_a) * n, 2),
            "breakeven_months_with": round(be_months, 1), "required_extra_months": round(be_months - la, 1),
            "required_extra_trader_months_total": round(max(0.0, be_months - la) * n, 0),
            "breakeven_lifetime_multiple": round(fa / fs, 2), "verdict": "recovers" if life_s >= life_a else "does not recover"}
