"""Post-entry risk monitor: alerts only. It never closes, reduces or blocks anything; it tells the trader what changed
after an entry was admitted. (Sentinel's checks run at admission; afterwards an open book can drift over budget.)

Alerts, each with its reason:
  over_budget    the open book's worst loss at BTC ±5% / IV +10 pts is above the trader's budget
  near_budget    it is above 90% of the budget
  near_stop      a bot's equity has used 75% or more of its distance to its trailing stop
  expiry_soon    a short leg settles within 6 hours (prices move fastest near expiry)
  health_locked  market health is below 40, so new risk is locked; open positions are not touched

Not evaluated for benefit. In the 12 study weeks, v3's book was over budget in 95 of 2,016 hours (STUDY_V3.md, Table 2),
so the over-budget alert would have fired in those hours.
"""
import study
from replay2 import BUDGET

HOUR = 3600


def check(book, S, t, health=None, budget=BUDGET, stop=0.10, stop_rule="scaled"):
    """book: {bot: {"cash", "legs", "peak", "stopped"}} as in forward.py's state. Returns (stress, alerts)."""
    legs = [L for b in book.values() for L in b["legs"]]
    stress = round(float(-min(study.scen_pnl(legs, S, t))), 2) if legs else 0.0
    out = []
    if legs and stress > budget:
        out.append({"kind": "over_budget", "level": "high",
                    "text": f"Open book's worst shock loss ${stress:,.0f} is over your ${budget:,.0f} budget. "
                            "Sentinel does not close positions; reducing is your call."})
    elif legs and stress > 0.9 * budget:
        out.append({"kind": "near_budget", "level": "medium",
                    "text": f"Open book's worst shock loss ${stress:,.0f} is within 10% of your ${budget:,.0f} budget."})
    for name, b in book.items():
        if not b["legs"]:
            continue
        eq = b["cash"] + sum(L["qty"] * L["last"] for L in b["legs"])
        size = max(abs(L["qty"]) for L in b["legs"])
        if stop_rule and not b.get("stopped"):
            floor = b["peak"] - stop * b["peak"] * size if stop_rule == "scaled" else (1 - stop) * b["peak"]
            room = b["peak"] - floor
            if room > 0 and (b["peak"] - eq) >= 0.75 * room:
                out.append({"kind": "near_stop", "level": "medium", "bot": name,
                            "text": f"{name}: equity ${eq:,.0f} has used {(b['peak'] - eq) / room:.0%} of the distance "
                                    f"to its stop (${floor:,.0f})."})
        soon = [L for L in b["legs"] if 0 < L["settle"] - t <= 6 * HOUR]
        if soon:
            h = min(L["settle"] - t for L in soon) / HOUR
            out.append({"kind": "expiry_soon", "level": "low", "bot": name,
                        "text": f"{name}: {len(soon)} short leg(s) settle in {h:.1f} h; prices move fastest near expiry."})
    if health is not None and health.get("locked"):
        out.append({"kind": "health_locked", "level": "medium",
                    "text": f"Market health {health.get('health', 0):.0f}: new risk is locked. Open positions are not touched."})
    return stress, out
