# Forward paper test of Sentinel v3: pre-registration (committed 16 Dec 2026, before the first decision)

> **Added 17 Dec, not part of the pre-registration.** Commit `6c6995b` is in the team's private repository; the public
> repository is a snapshot. SHA-256 at publication, 17 Dec (unchanged since `6c6995b`), so anyone can check the
> frozen files with `shasum -a 256 tqe.py data/tqe_model.json`:
> - `tqe.py`: `345dd7ee25430d257b3a7719d9c157fd1637076acf26a34f5810431f23e11055`
> - `data/tqe_model.json`: `4250c4ae5c54af1ad958b303a523cc115f65720e352bb72de8d7bb002d309364`

- **Policy:** Sentinel v3 exactly as frozen at commit `6c6995b` (Trade Quality Engine, `tqe.py`, with the v2 gate:
  fair budget sharing, position-scaled stops, health locks). No parameter may change during the window.
- **Shadow:** Sentinel v2 (same gate, no Trade Quality Engine) runs on the same quotes as the comparison.
- **Bots:** Straddle 3d ATM and Strangle 7d ±5%, 1 BTC each on a $20,000 sleeve, as in every study.
- **Window:** decisions at the 12:00 UTC bar each day from **16 Dec 2026 12:00 UTC** to **31 Dec 2026 12:00 UTC**.
- **Data:** public Delta Exchange India quotes recorded every 5 minutes by `record_quotes.py` and public hourly
  BTC mark candles. No keys, no orders, paper only.
- **Primary convention:** the study's (decide at the 12:00 bar on marks; fill at the first snapshot after 13:00 at
  mark − 1.5%; stops and exits at mark + 1.5%; settlement at the BTC mark).
- **Secondary:** the executable cost of every fill (best bid or ask plus Delta's fee) is logged beside it.
- **Endpoint:** marked P&L of v3 vs the v2 shadow, plus every decision with its reason. Interim results may be
  shown on 17 Dec, labelled as interim; with this few decisions no statistical claim is possible.
- **Ledger:** `data/forward/ledger.jsonl`, append-only. Every row is reported, including losses and missed snapshots.

## Amendment 1 (16 Dec 2026, ~01:30 IST, about 16 hours before the first decision). Runner only; no policy change.
Found on review of `forward.py`; `tqe.py`, `data/tqe_model.json`, the gate, the budget, the bots and the cost
convention are unchanged.
1. **Settle before deciding.** The runner decided at 12:05 UTC and settled at 12:06, so a bot whose option expired
   at 12:00 could not re-enter that day, unlike `study.simulate` (which settles, fills and marks a bar before deciding
   on it). Now each bar is marked first. This would first have mattered on 19 Dec.
2. **Survive errors.** One failed public API call ended the whole run. Errors are now logged as `error` rows and
   retried every minute.
3. **No stale cache.** A candle page fetched before its bar was published stayed cached, which could block a
   decision for the whole day. It is now fetched again.
4. **Missed bars are reported.** A decision bar with no recorded quotes within 20 minutes (Mac asleep, recorder
   down) is logged once as `missed_decision`. Before, it was either never logged or logged every minute.
5. **More logging.** Every listed entry now logs its executable cost and the joint stress numbers (book now, all
   requests at 1 BTC, allowed size), so each decision has a full receipt. An option without a mark counts as no
   listing, as in the study.

Checked by `tests/test_forward.py` (no network) and one dry-run decision on live quotes into a scratch folder,
not the ledger (15 Dec 19:00 UTC bar: both bots APPROVE, IV 66–68% vs forecast 56–60%; joint stress $1,970).

## Amendment 2 (16 Dec 2026, ~02:00 IST, about 15 hours before the first decision). Two comparison books added.
The v3 book, the v2 shadow and every parameter are unchanged. Two more books now run on the same quotes, frozen
before any forward data exists, so the forward window can answer "does Sentinel beat a fixed size?" on unseen data
(the playbook's "freeze a constant size, then test it on the next unseen window"):
1. **`fixed_022`**: every entry at 0.22 BTC with the study's plain 10% trailing stop; no health lock, no gate, no
   forecast (study policy D). 0.22 BTC was picked in hindsight on the 12 study weeks (v1's average size); it is
   frozen here and tested only on dates after it was picked.
2. **`unmanaged`**: the original bots at 1 BTC with no controls (study policy A).

Same fill, cost, settlement and stop-timing conventions as the other books. No book models a margin call (the
study does; it never fired for v3). **Endpoints added:** marked P&L of v3 vs `fixed_022` and vs `unmanaged`, reported
whichever way they go. Checked by `tests/test_forward_books.py` (no network) and one dry-run decision on live quotes
into a scratch folder (15 Dec 20:00 UTC bar: v3 and v2 both bots at 1.0 BTC, fixed book 0.22, unmanaged 1.0).
