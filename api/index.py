"""Vercel entry point: the same server.H handler as the local demo, with state in /tmp (the bundle is read-only).

vercel.json rewrites /api/<rest> to /api/index?__p=<rest>; the handler puts the original path back before routing.
"""
import os
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_STATE_DIR", "/tmp/sentinel")
os.environ.setdefault("SENTINEL_DB", "/tmp/sentinel/ledger.sqlite")
os.environ.setdefault("SENTINEL_HOSTED", "1")
Path("/tmp/sentinel").mkdir(parents=True, exist_ok=True)

import server  # noqa: E402


def original_path(raw):
    u = urlsplit(raw)
    q = parse_qsl(u.query, keep_blank_values=True)
    rest = [v for k, v in q if k == "__p"]
    if not rest:
        return raw
    keep = urlencode([(k, v) for k, v in q if k != "__p"])
    return "/api/" + rest[0].lstrip("/") + ("?" + keep if keep else "")


class handler(server.H):
    def do_GET(self):
        self.path = original_path(self.path)
        return super().do_GET()

    def do_POST(self):
        self.path = original_path(self.path)
        return super().do_POST()
