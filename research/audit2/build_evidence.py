"""Assembles data/corrected_evidence.json from research/audit2/out/{common_endpoint,exposure_match,forecast_check}.json
and adds one statistic: paired daily-P&L differences, v3 minus each exposure-matched fixed-size run, with the
handover's own method (84 daily differences, 12 weekly blocks resampled with replacement, 10,000 resamples, seed 0,
95% percentile interval of the resampled total). The method is checked first: it must reproduce the handover's
E minus H figures (total -1,470, t -0.32, CI [-11,429, +4,794]).
    .venv/bin/python research/audit2/build_evidence.py
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lib  # noqa: E402

K = 2017


def daily(eq):
    eq = np.asarray(eq[:K], float)
    return np.diff(np.concatenate([[lib.START], eq[23::24]]))


def paired(eq_a, eq_b):
    d = daily(eq_a) - daily(eq_b)
    blocks = [d[i * 7:(i + 1) * 7] for i in range(12)]
    rng = np.random.default_rng(0)
    tot = [sum(blocks[j].sum() for j in rng.integers(0, 12, 12)) for _ in range(10_000)]
    lo, hi = np.percentile(tot, [2.5, 97.5])
    return {"total_usd": round(float(d.sum()), 2), "daily_t": round(float(d.mean() / (d.std(ddof=1) / np.sqrt(len(d)))), 2),
            "ci95_usd": [round(float(lo)), round(float(hi))], "n_days": len(d)}


def main():
    ce = json.loads((lib.OUT / "common_endpoint.json").read_text())
    em = json.loads((lib.OUT / "exposure_match.json").read_text())
    fc = json.loads((lib.OUT / "forecast_check.json").read_text())
    E = lib.load_cont("E_v3_tqe")["path"]["equity"]; H = lib.load_cont("H_matched_v3")["path"]["equity"]
    check = paired(E, H)
    assert check["total_usd"] == -1470.5 and check["daily_t"] == -0.32 and check["ci95_usd"] == [-11429, 4794], check
    pairs = {"E_minus_H_0.05 (method check)": check}
    for m, v in em["matched"].items():
        s = v["size_btc_per_bot"]
        eq = json.loads((lib.OUT / "fixed" / f"size_{s:.3f}.json").read_text())["path"]["equity"]
        pairs[f"E_minus_fixed_{s:.3f}_{m}_matched"] = paired(E, eq)
        v["paired_v3_minus_this"] = pairs[f"E_minus_fixed_{s:.3f}_{m}_matched"]
    (lib.OUT / "paired_matched.json").write_text(json.dumps(pairs, indent=1))
    pol = {n: {k: r[k] for k in ("equity_end", "return_pct", "mdd_pct", "trades", "delta_fees_usd", "option_notional_usd")}
           for n, r in ce["policies"].items()}
    h72, h168, ins = fc["holdout"]["72"], fc["holdout"]["168"], fc["in_study"]
    out = {
        "generated_by": "research/audit2/build_evidence.py (inputs: research/audit2/out/*.json)",
        "common_end_ts": ce["common_end_ts"], "common_end_utc": ce["common_end_utc"], "start_utc": ce["start_utc"],
        "mark_convention": "engine hourly equity = cash + sum(qty x last option mark); no exit cost; same for all",
        "fee_definition": "delta_case.py rule, rates from data/delta_case.json fee_rates; entry exact, early-exit "
                          "estimated, settlement excluded; events at or before common_end only",
        "policies": pol,
        "A_open_position_at_common_end": {k: ce["policies"]["A_unmanaged"][k] for k in
                                          ("trades_open_at_end", "open_liability_at_mark_usd",
                                           "equity_end_if_bought_back_at_mark_plus_1.5pct")},
        "own_end_for_reference": {n: {"end_utc": r["own_end_utc"], "equity": r["own_end_equity"],
                                      "return_pct": r["own_end_return_pct"]} for n, r in ce["policies"].items()},
        "fees_v3_vs_A_usd": ce["fees_v3_vs_A_usd"],
        "fees_vs_v3": ce["fees_vs_v3"],
        "exposure_matching": {
            "H_size_source": "data/study_v3_table.json policies.E_v3_tqe.avg_size_per_request = accepted_btc/requests "
                             "= 6.9/137 = 0.0504 -> round(.,2) = 0.05 (study_v3_table.py main(); weekly-mark runs; "
                             "per bot per entry request, 128 of 137 requests held at size 0)",
            "definitions": {"btc": "mean over all 2,017 common-period hours of sum over both bots of per-leg size (BTC)",
                            "stress": "mean over all hours of -min SCEN BS P&L of open legs ($), 0 when flat",
                            "notional": "mean over all hours of sum |qty| x BTC mark over open legs ($)"},
            "v3": em["v3_E"]["metrics"], "H_0.05": em["H_0.05"]["metrics"],
            "ratio_v3_over_H": em["H_0.05"]["ratio_v3_over_H"],
            "label_matched_accurate": False,
            "exploratory_matched_runs": em["matched"],
            "note": "EXPLORATORY, in-sample, post hoc; each run matches ONE metric; none matches all three."},
        "forecast": {
            "holdout_72h": {k: h72[k] for k in ("recomputed_qlike_ridge", "recomputed_qlike_ewma_72h", "relative_reduction_pct",
                                                "n_train", "n_holdout", "holdout_feature_time_utc", "holdout_target_window_utc",
                                                "train_feature_time_utc", "train_targets_overlapping_holdout_targets",
                                                "holdout_loss_diff_weekblock_bootstrap_95ci")},
            "holdout_168h": {k: h168[k] for k in ("recomputed_qlike_ridge", "recomputed_qlike_ewma_72h", "relative_reduction_pct",
                                                  "n_train", "n_holdout", "holdout_feature_time_utc", "holdout_target_window_utc",
                                                  "train_feature_time_utc", "train_targets_overlapping_holdout_targets",
                                                  "holdout_loss_diff_weekblock_bootstrap_95ci")},
            "holdout_used_for_model_selection": True,
            "frozen_model_refit_on_train_plus_holdout": True,
            "in_study": {k: ins[k] for k in ("n", "qlike_forecast", "qlike_implied", "relative_reduction_pct",
                                             "decision_times_utc", "distinct_decision_days", "horizons_h", "calendar_weeks",
                                             "share_obs_forecast_better", "loss_diff_weekblock_bootstrap_95ci")},
            "note": "forecast-loss (QLIKE) comparisons only; they are not trading-return improvements"},
        "leakage": {
            "U1": "NOT prospective. U1 windows end on or before 20 Nov 2025; the frozen ridge (data/tqe_model.json) was "
                  "fitted on samples whose features start 22 Nov 2025 19:00 UTC and whose target windows end by "
                  "16 Sep 2026 19:00 UTC, and ridge-vs-EWMA was chosen on a Jul-Sep 2026 holdout. Every U1 decision "
                  "would use parameters estimated on later data (look-ahead in the parameters).",
            "U2": "NOT clean. U2 (20 Nov 2025 -> 17 Sep 2026) contains the ridge's entire training-target span "
                  "(22 Nov 2025 -> 16 Sep 2026) and its model-selection holdout (Jul-Sep 2026): the forecast would be "
                  "scored on volatility it was fitted to (in-sample). F_vol_target's reference vol (0.3381) is also "
                  "estimated on 8 Apr-16 Sep 2026, inside U2."},
    }
    (lib.ROOT / "data" / "corrected_evidence.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(pairs, indent=1))


if __name__ == "__main__":
    main()
