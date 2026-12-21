---
date: 2026-12-21
agent: dispatch
branch: dispatch/fix-live-trading-exit-fee-stale-notional
pr: 201
lane: directional
files: [src/live_trading.py, tests/test_live_trading.py]
---

# `close_long()`'s exit-fee fallback used stale entry notional, not exit notional

## What I did this run

Started per routine: `git fetch`/checkout master (already up to date, HEAD `d4b487c`,
unchanged since 2026-11-19 — the 7 directional-lane files have now been frozen for 32
days while 55 PRs sit open), read `CLAUDE.md`, read `WORKLOG.md`, and checked
`worklog/` + the open-PR list before picking a task. Five-plus consecutive prior dispatch
runs (#182/#184/#185/#186/#198/#199/#200, and `lane-bug-hunt-1217`/`-exhausted-env-deps-gap`)
had already exhaustively swept these same 7 files for the "mirror-bug" shape (long/short
asymmetry, dead params, sign mismatches, off-by-one warm-ups) and found nothing new —
every candidate matched an already-open PR. Re-running that same sweep a sixth time
would almost certainly reproduce the same null result, so instead of (a) analyzing
forward-test results (not possible — `data/` is gitignored and absent in this sandbox,
confirmed again this run, consistent with every prior run) or defaulting to a status-pass
no-op, I ran a **differently-shaped** sweep: cost-accounting correctness specifically
(fee computed on the wrong base, round-trip cost double/under-counted, unit mismatches),
since that's the repo's own stated "Core principle" and hadn't been the focus of prior
passes.

## The bug

`src/live_trading.py:359` (before fix):
```python
exit_fee = float(order.get('fee', {}).get('cost', 0) or pos.size_usd * FEE_RATE)
```
`pos.size_usd` is the USD notional **at entry** (`LivePosition.size_usd`, set once in
`open_long()`, never updated after). When Kraken's sell-order response omits fee data
(the same ambiguity `close_long()` already polls `fetch_order()` for a few lines above —
ambiguous/incomplete order data is a documented real failure mode here), the fallback
estimated the exit fee from the **entry**-time notional instead of the **exit**-time
notional (`pos.size * exec_price`, both already in scope). Price moving between entry
and exit (the normal case for a TP/SL exit) skews the fee estimate, `total_fees`, and
the trade's realized `pnl`/`pnl_pct` — under-counting on a winner, over-counting on a
loser. `open_long()`'s equivalent entry-side fallback (line 275) is already correct,
since the entry notional *is* the right base there; this just brings the exit side in
line.

**Fix:** `pos.size_usd * FEE_RATE` → `pos.size * exec_price * FEE_RATE`.

Cross-checked against all 52 then-open PRs via `gh api .../pulls` (title/body grep for
`size_usd`, `exit_fee`, `FEE_RATE`) — not a duplicate of any.

## Verification

- Added `test_exit_fee_fallback_uses_exit_notional_not_entry_notional` in
  `tests/test_live_trading.py`: entry at $50,000 (`size_usd=$50`), exit at $55,000 with
  `fee.cost=0`, asserts the fallback charges fee on the $55 exit notional, not the stale
  $50.
- `python -m pytest tests/ -q`: **3654 passed, 0 failed** (3653 baseline + 1 new test).

## Sandbox note (recurrence of a known, still-unfixed gap)

This session's container again had none of `fastapi`/`pytest-asyncio`/`scikit-learn`
installed (pinned in `requirements.txt`), which aborts collection entirely
("Interrupted: 2 errors during collection") until `pip install -r requirements.txt` is
run locally — first documented 2026-12-05 in
`worklog/2026-12-05-dispatch-lane-bug-hunt-exhausted-env-deps-gap.md` (still an open PR,
unmerged, 16 days later). Tried again this run to fix it properly via
`update_environment` (add a `pip install -r requirements.txt` setup script to the `mtsm`
environment) — refused again, same reason as last time: it requires a human to approve
in an interactive session, and nobody is present on this scheduled run. **Still needs the
owner**: next "Run now" of this routine, or any interactive session on `mtsm`, approve
that setup-script addition when prompted (or add it directly in that environment's
settings) — `pip install -r requirements.txt` once at container build, idempotent, no
secrets. Until then every dispatch run will keep re-discovering this from scratch.

## What I did not do

Did not touch the merge-backlog question again (55 open PRs, 0 merges since 2026-11-20 —
31 days; already escalated to the owner via push notification on 2026-12-19's run per
that worklog entry; nothing material has changed in the 2 days since, so no new
notification this run). Did not open a 6th near-duplicate status-pass/bug-hunt PR. Did
not touch any file outside this lane.
