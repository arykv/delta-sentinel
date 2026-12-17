"""Replay a real BTC window from Delta Exchange history: one short-straddle Trading Bot, unmanaged vs Sentinel.

    python replay.py --start "2026-12-03 09:00" --end "2026-12-07 09:00" --out data/replay_dec5.json

Data: Delta India BTCUSD 1h candles (data/btc_1h.json, fetched from /v2/history/candles).
Model assumptions (stated in the output): implied vol proxy = 1.1 x 24h realised vol (floor 35%),
Black-Scholes pricing, exchange-style 10% short-option margin, slippage that widens with volatility.
"""
import argparse
import calendar
import json
import math
import time
from pathlib import Path

import numpy as np

from engine import BOCPD, Fingerprint, Guardrails, Leg, assess, book_greeks, margin_required, narrate, HOURS_PER_YEAR

HERE = Path(__file__).parent


def ts(s):
    return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M"))


class Account:
    def __init__(self, name, equity, managed):
        self.name, self.cash, self.managed = name, equity, managed
        self.legs, self.paused_until, self.healthy_run = [], -1, 0
        self.liquidated, self.hold_entries = False, False
        self.peak_margin = 0.0

    def equity(self, S, t, vol):
        return self.cash + (book_greeks(self.legs, S, t, vol)[0] if self.legs else 0.0)

    def close(self, frac, S, t, vol, slip):
        """Buy back `frac` of every short leg, paying slippage on the option value."""
        for L in self.legs:
            p = L.value(S, t, vol)[0]
            q = L.qty * frac
            self.cash += q * p * (1 + slip) if q < 0 else q * p
            L.qty -= q
        self.legs = [L for L in self.legs if abs(L.qty) > 1e-9]


def run(candles, start, end, size_btc, equity0, tenor_h, entry_hour):
    times = [c["time"] for c in candles]
    i0, i1 = times.index(start), times.index(end)
    closes = np.array([c["close"] for c in candles], float)
    lr = np.diff(np.log(closes), prepend=np.log(closes[0]))
    rv = np.array([lr[max(0, i - 23):i + 1].std() * math.sqrt(HOURS_PER_YEAR) for i in range(len(lr))])
    rv7 = np.array([lr[max(0, i - 167):i + 1].std() * math.sqrt(HOURS_PER_YEAR) for i in range(len(lr))])
    ivp = np.maximum(0.35, 0.5 * rv + 0.5 * rv7 + 0.05)                 # implied-vol proxy

    base = slice(i0 - 24 * 60, i0)                                       # 60-day "backtest" fingerprint
    fp = Fingerprint(vol_samples=rv[base], slip_median=0.005, hours=24 * 60)
    rv_med = float(np.median(rv[base]))
    bocpd = BOCPD()
    for x in lr[i0 - 24 * 14:i0]:                                        # warm up on the prior two weeks
        bocpd.update(float(x))

    guards = Guardrails()
    accts = [Account("unmanaged", equity0, False), Account("sentinel", equity0, True)]
    timeline, events = [], []
    for i in range(i0, i1 + 1):
        S, t = float(closes[i]), i
        vol = float(ivp[i])
        slip = 0.005 * (max(rv[i], 1e-6) / rv_med) ** 1.5
        cp = bocpd.update(float(lr[i]))
        hour = time.gmtime(times[i]).tm_hour
        row = {"t": times[i], "price": round(S, 1), "iv": round(vol, 3), "rv": round(float(rv[i]), 3),
               "slip": round(slip, 4), "cp": round(cp, 3)}
        for A in accts:
            if A.liquidated:
                row[A.name] = {"equity": round(A.cash, 1), "margin_used": 0, "qty": 0, "status": "liquidated"}
                continue
            # expiry: settle legs at intrinsic
            for L in list(A.legs):
                if t >= L.expiry_h:
                    A.cash += L.qty * max(0.0, (S - L.strike) if L.kind == "C" else (L.strike - S)); A.legs.remove(L)
            eq = A.equity(S, t, vol)
            h = assess(fp, float(rv[i]), cp, slip, A.legs, S, t, vol, eq)
            action = ""
            if A.managed:
                if h.status == "critical" and A.legs:
                    A.close(1.0, S, t, vol, slip); A.paused_until = t + guards.resume_after_h
                    action = "flattened all legs, bot paused"
                elif h.status == "watch" and A.legs and not A.hold_entries:
                    A.close(0.5, S, t, vol, slip); A.hold_entries = True
                    action = "halved size, holding new webhook entries"
                elif h.status == "critical" and not A.legs:
                    A.paused_until = max(A.paused_until, t + guards.resume_after_h)
                A.healthy_run = A.healthy_run + 1 if h.status == "healthy" else 0
                if A.hold_entries and A.healthy_run >= guards.resume_after_h:
                    A.hold_entries = False; action = action or "conditions back to normal: entries resumed"
            # the bot's own signal: sell a fresh ATM straddle at the entry hour when flat
            blocked = A.managed and (A.hold_entries or t < A.paused_until or h.status != "healthy")
            if hour == entry_hour and not A.legs and not blocked:
                K = round(S / 500) * 500
                for kind in ("C", "P"):
                    p = Leg(kind, K, t + tenor_h, -size_btc, 0).value(S, t, vol)[0]
                    A.legs.append(Leg(kind, K, t + tenor_h, -size_btc, p))
                    A.cash += size_btc * p * (1 - slip)
                ev = f"bot sold {size_btc:g} BTC {K:.0f} straddle, {tenor_h // 24}-day"
                if A.managed:
                    action = (action + "; " if action else "") + ev
                else:
                    events.append({"t": times[i], "acct": A.name, "text": ev})
            eq = A.equity(S, t, vol)
            im, mm = margin_required(A.legs, S)
            if A.legs and eq < mm:                                        # liquidation engine
                A.close(1.0, S, t, vol, slip * 3); A.liquidated = True
                events.append({"t": times[i], "acct": A.name, "text": f"LIQUIDATED: equity ${eq:,.0f} < maintenance ${mm:,.0f}"})
                eq = A.cash
            used = im / max(eq, 1) if A.legs else 0.0
            A.peak_margin = max(A.peak_margin, used)
            _, d, g, ve = book_greeks(A.legs, S, t, vol) if A.legs else (0, 0, 0, 0)
            row[A.name] = {"equity": round(eq, 1), "margin_used": round(used, 3), "qty": round(sum(abs(L.qty) for L in A.legs), 3),
                           "delta": round(d, 3), "gamma": round(g, 6), "vega": round(ve, 1),
                           "score": h.score, "parts": h.parts, "status": "liquidated" if A.liquidated else h.status}
            if A.managed:
                row[A.name]["action"] = action
                row[A.name]["narration"] = narrate(h, action) if (action or h.status != "healthy") else ""
                if action:
                    events.append({"t": times[i], "acct": A.name, "text": action, "why": narrate(h, action)})
        timeline.append(row)
    summary = {a.name: {"final_equity": round(a.equity(float(closes[i1]), i1, float(ivp[i1])) if not a.liquidated else a.cash, 1),
                        "pnl_pct": None, "peak_margin_used": round(a.peak_margin, 3), "liquidated": a.liquidated} for a in accts}
    for k in summary:
        summary[k]["pnl_pct"] = round(summary[k]["final_equity"] / equity0 - 1, 4)
    return {"timeline": timeline, "events": events, "summary": summary,
            "setup": {"equity": equity0, "size_btc": size_btc, "tenor_days": tenor_h // 24, "entry_hour_utc": entry_hour,
                      "baseline_days": 60, "rv_median": round(rv_med, 3)},
            "assumptions": ["Real Delta India BTCUSD 1h prices.",
                            "Implied vol proxy = average of 24h and 7-day realised vol + 5 vol points, 35% floor (historical option IV not used).",
                            "Black-Scholes pricing, r = 0. Margin: 10% of spot per short BTC, maintenance 50% of initial.",
                            "Slippage 0.5% of premium in normal vol, widening with vol^1.5; liquidation fills at 3x slippage."]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-12-01 09:00")
    ap.add_argument("--end", default="2026-12-07 09:00")
    ap.add_argument("--size", type=float, default=1.0)
    ap.add_argument("--equity", type=float, default=20000)
    ap.add_argument("--tenor-days", type=int, default=5)
    ap.add_argument("--entry-hour", type=int, default=9)
    ap.add_argument("--out", default=str(HERE / "data" / "replay_dec5.json"))
    a = ap.parse_args()
    candles = json.load(open(HERE / "data" / "btc_1h.json"))
    res = run(candles, ts(a.start), ts(a.end), a.size, a.equity, a.tenor_days * 24, a.entry_hour)
    Path(a.out).write_text(json.dumps(res))
    print(json.dumps(res["summary"], indent=1))
    for e in res["events"]:
        print(time.strftime("%d %b %H:%M", time.gmtime(e["t"])), e["acct"], "|", e["text"])


if __name__ == "__main__":
    main()
