"""Task 5: list every place that still shows the weekly-accounting headline (v3 "+9.1%" / "+9.06%" / "+$3,625",
the 12 one-week-runs sum) or calls H "v3's exposure". Read-only text scan; nothing is edited.
The PDF and PNG files are binary and are NOT scanned (their text is generated from the .md/.html listed).
    .venv/bin/python research/audit2/stale_claims.py      # writes research/audit2/out/stale_claims.json
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
ROOT = Path(__file__).resolve().parents[2]
FILES = ["README.md", "FINALS_PREP.md", "WHERE_WE_ARE.md", "RESULTS.md", "STUDY.md", "STUDY_V2.md", "STUDY_V3.md",
         "web/index.html", "CONTEXT_FOR_GPT.md", "briefing/DELTA_SENTINEL_MASTER_BRIEFING.md",
         "briefing/DELTA_SENTINEL_MASTER_BRIEFING.html", "briefing/src/BRIEFING.template.md", "briefing/fill.py",
         "SENTINEL_INDEPENDENT_AUDIT_HANDOVER.md"]
PATTERNS = {"v3_weekly_pct": r"\+9\.1\b|\+9\.1%|\+9\.06|\+9%|9\.06%",
            "v3_weekly_usd": r"\+\$3,6(24|25)|\$3,6(24|25)|3,624\.51|\+3,6(24|25)",
            "weekly_sum_label": r"sum of 12 one-week runs|12 one-week runs|sum_of_weeks_pct|no losing week",
            "H_called_exposure": r"v3's average exposure|v3.s exposure|exposure-matched|average exposure\)"}


def main():
    hits = []
    for f in FILES:
        p = ROOT / f
        if not p.exists():
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            for key, pat in PATTERNS.items():
                for m in re.finditer(pat, line):
                    s = max(0, m.start() - 80)
                    hits.append({"file": f, "line": n, "pattern": key, "match": m.group(0),
                                 "context": line[s:m.end() + 80].replace("\n", " ")})
    (ROOT / "research" / "audit2" / "out" / "stale_claims.json").write_text(json.dumps(hits, indent=1))
    seen = set()
    for h in hits:
        k = (h["file"], h["line"], h["pattern"])
        if k in seen:
            continue
        seen.add(k)
        print(f'{h["file"]}:{h["line"]} [{h["pattern"]}] ...{h["context"][:200]}...')


if __name__ == "__main__":
    main()
