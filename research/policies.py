"""Policy definitions used by the audit: the study's frozen definitions, copied verbatim from data/study_v3_table.json
(A-E, T, G, F, H) plus audit-only baselines defined BEFORE any audit result was seen (16 Dec 2026, 04:00 IST)."""
ALL3 = ("vol_ratio", "shock", "changepoint")
V2 = dict(stops=True, gate=True, health=ALL3, fair=True, stop_scaled=True)
POLICIES = {
    "A_unmanaged": dict(stops=False),
    "B_stops": dict(stops=True),
    "C_v2": V2,
    "D_fixed_0.22": dict(stops=True, size=0.22),
    "E_v3_tqe": dict(V2, tqe=True),
    "T_drawdown": dict(stops=True, ddthr=0.05),
    "G_drawdown_only": dict(stops=False, ddthr=0.05),
    "F_vol_target": dict(stops=True, stop_scaled=True, voltarget=0.3381),
    "H_matched_v3": dict(stops=True, stop_scaled=True, size=0.05),
}
# audit-only baselines (not in the study)
EXTRA = {
    "K_fixed_fractional": dict(stops=True, frac=0.22),     # 0.22 BTC per $40k of current account equity, plain stop
    "Z_never_trade": None,                                 # cash: P&L 0 by definition
}
