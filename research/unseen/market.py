"""Market data for the untouched pre-study period, shaped exactly like study.Market so the validated engine and the
frozen v3 engine run unchanged. Only differences: the full catalogue, BTC history from an earlier start, option
marks fetched from each option's launch (study.Market floors that at 1 Aug 2026), and an index so choosing a
listing stays fast over ~100k contracts. New API responses go to research/cache/raw (common.py)."""
import bisect
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import common  # noqa: E402,F401

import study  # noqa: E402
from marketdata import candles  # noqa: E402

HERE = Path(__file__).parent
HOUR, DAY = 3600, 86400


class UnseenMarket(study.Market):
    def __init__(self, und_start, end, settle_from=None, settle_to=None):
        self.und = candles("MARK:BTCUSD", und_start, end)
        cat = json.loads((HERE / "expired_btc_options_full.json").read_text())
        opts = [dict(o, settle=study.parse_t(o["settlement_time"]), launch=study.parse_t(o["launch_time"])) for o in cat]
        if settle_from:
            opts = [o for o in opts if o["settle"] >= settle_from]
        if settle_to:
            opts = [o for o in opts if o["settle"] <= settle_to]
        self.opts = sorted(opts, key=lambda o: o["settle"])
        self._settles = [o["settle"] for o in self.opts]
        self.by_sym = {o["symbol"]: o for o in self.opts}
        self.marks = {}
        self.mut = None

    def candidates(self, t):
        lo = bisect.bisect_left(self._settles, t + 24 * HOUR)
        hi = bisect.bisect_right(self._settles, t + 60 * DAY)
        return [o for o in self.opts[lo:hi] if o["launch"] <= t]

    def mark(self, sym):
        if sym not in self.marks:
            o = self.by_sym[sym]
            self.marks[sym] = candles("MARK:" + sym, o["launch"] - (o["launch"] % HOUR), o["settle"] + 2 * HOUR)
        return self.marks[sym]
