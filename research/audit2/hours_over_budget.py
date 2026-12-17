"""Hours each policy's open book spent above the $3,000 stress budget in the continuous audit run (research/audit/out/
modes_*.json, field continuous.path.stress), over the whole run and up to the common end (10 Dec 2026 00:00 UTC).
Writes research/audit2/out/hours_over_budget.json. Read-only on the audit outputs."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUDGET, COMMON_END = 3000.0, 1796860800
out = {}
for f in sorted((ROOT / "research/audit/out").glob("modes_*.json")):
    p = json.loads(f.read_text())["continuous"]["path"]
    rows = list(zip(p["t"], p["stress"]))
    over = [(t, s) for t, s in rows if s > BUDGET + 1e-6]
    common = [(t, s) for t, s in over if t <= COMMON_END]
    out[f.stem.replace("modes_", "")] = {
        "hours_over_budget": len(over), "peak_stress": round(max((s for _, s in rows), default=0.0), 2),
        "hours_over_budget_to_common_end": len(common),
        "peak_t_utc": __import__("time").strftime("%Y-%m-%d %H:%M", __import__("time").gmtime(max(rows, key=lambda r: r[1])[0])) if rows else None}
(ROOT / "research/audit2/out/hours_over_budget.json").write_text(json.dumps({"budget_usd": BUDGET, "policies": out}, indent=1))
print(json.dumps(out, indent=1))
