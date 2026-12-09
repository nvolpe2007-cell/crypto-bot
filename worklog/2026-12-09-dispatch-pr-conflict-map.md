---
date: 2026-12-09
agent: dispatch
branch: dispatch/pr-conflict-map-1209
pr: n/a — read-only run, no PR
lane: directional (read-only; no src/ or test file touched)
files: []
---

# Lane bug-hunt still exhausted — but found a NEW pairwise-conflict map among open directional PRs

## Priority checklist, in order

- **(a) Analyze forward-test / paper-trading results** — not executable: `data/` is
  gitignored and absent in this sandboxed session (no `trade_journal.csv`, no
  `*_state.json`), same as every prior run.
- **(b) Small, safe, testable improvement** — did a genuine fresh bug hunt (below)
  rather than defaulting to (c). Came back empty, same conclusion as the 2026-12-05
  exhaustive sweep, now extended to cover `src/live_trading.py` too.
- **(c) Read-only status pass** — this entry. Deliberately *not* another PR-count
  (#182/#184/#185/#186/#187 already did that). The new thing here: a **pairwise
  merge-conflict map** between open directional-lane PRs, which no prior status pass
  computed — they only checked each PR's `mergeable_state` against `master`
  individually, never against each other.

## 1. `src/live_trading.py` read end-to-end (1063 lines) — zero new findings

The 2026-12-05 bug-hunt (`dispatch/lane-bug-hunt-exhausted-env-deps-gap`) read
`entry_checklist.py`, `indicators.py`, `pairs_strategy.py`, `orderflow_ws.py`, and
`scientific_strategy.py` end-to-end but explicitly skipped the two largest lane files
(`paper_trading.py` at 2891 lines, `live_trading.py` at 1063 lines) as too large for
that pass. Read `live_trading.py` fully this run, checking for the same bug shapes
prior runs have found there (persistence gaps, concurrency races between the SL/TP
watcher and the main loop, missing caps, long/short asymmetry, cost-gate parity with
paper). Specific hypotheses checked and ruled out:

- **Dead/unused `pos_side` local** (line ~715, `pos_side = pos.entry_signal.signal if
  pos and pos.entry_signal else None`) — computed every tick, never read anywhere else
  in the function. Looks like vestigial short-side scaffolding, but `live_trading.py`
  is long-only by design (`ENABLE_SHORTS` only warns, doesn't implement — PR #103,
  already open) and this is genuinely inert, not a behavior bug. Not worth a PR on its
  own per CLAUDE.md's dead-code-distrust rule, and not a correctness issue either way.
- **`_sltp_watcher` vs. main-loop exit race** — this is exactly the shape PR #189
  already fixes (`close_long()` had no guard against a concurrent double-close); the
  gate the fix adds covers this watcher too. Nothing further found beyond what #189
  already catches.
- **Missing concurrent-position cap** — already PR #191.
- **Signal-exit churn with no debounce** — already PR #129 (ports paper's debounce).
- **Chandelier stop only ratchets up, never down** — correct for a long-only engine,
  not a bug.

Net: the "obvious mirror-bug" class called exhausted on 2026-12-05 for the other five
lane files now reads exhausted for `live_trading.py` too. `paper_trading.py`
(2891 lines, dominated by one ~2140-line function) remains the only lane file never
read in a single full pass; spot-checked its `_sltp_watcher` specifically (paper's
close methods are synchronous, no `await` between check-and-act, so the concurrent-close
race that applies to `live_trading.py` structurally cannot occur there) and its
save/load-positions code (see §2) rather than attempting a full read this run.

## 2. New: pairwise conflict map for the lane's most-recently-opened PRs (#129, #140, #159, #161, #189, #190, #191)

Tested every pair of these seven PRs against each other locally (merge, inspect,
`git merge --abort` — no commits pushed, no branch left behind) because three of them
(#159, #161, #190) all touch `_save_open_positions`/`_load_open_positions` in
`src/paper_trading.py`, and three more (#140, #189, #191) all touch `close_long`/the
main loop in `src/live_trading.py`. Result:

| Pair | Result |
|---|---|
| #159 (`liquidation_price`) + #161 (`prob_model_version`) | **Clean** — auto-merges |
| #159 + #190 (`entry_signal`) | **Conflict** — `src/paper_trading.py`, same insertion line in both `_save_open_positions` and `_load_open_positions` |
| #161 + #190 | **Conflict** — same two spots, same reason |
| #189 (close-long race) + #140 (notifier equity) | **Clean** |
| #189 + #191 (max-open-positions) | **Clean** — ran `tests/test_live_trading.py` on the merged result too: 116/116 pass |
| #189 + #140 + #191 (all three stacked) | **Clean** in `src/live_trading.py` |
| #129 (signal-exit debounce) + {#189+#140+#191} | **Conflict** — but only in `tests/test_live_trading.py`'s shared `from src.live_trading import (...)` block; `src/live_trading.py` itself merges clean |

Every conflict found is a **trivial 2-3 line textual splice** — both sides add one new
dict key / constructor kwarg / import name at the same line, nothing semantic clashes:

- `_save_open_positions`/`_load_open_positions`: whichever of #159/#161/#190 merges
  last just needs its one added line placed next to the other(s)' — e.g.
  `'liquidation_price': pos.liquidation_price,` and
  `'entry_signal': _signal_to_dict(pos.entry_signal),` both survive, in either order.
- `tests/test_live_trading.py` import list: #129 adds `_debounce_signal_exit,
  _reset_signal_exit_streak, ..., SIGNAL_EXIT_STREAK`; the other three add
  `_atr_alive, _max_open_positions_ok, ..., _ATR_ALIVE_FLOOR` — both additions coexist,
  no name collides.

This matches the "dirty PRs confirmed mechanical" pattern #186 already established for
the broader backlog, but localizes it specifically to the newest, highest-value PRs
(the three actual bug fixes from the last three days plus their two closest
neighbors) rather than the backlog in aggregate — useful if the owner merges these
roughly in the order they landed, since **#190 should go in before or after #159/#161
as one deliberate step, not assumed to apply standalone after the other two are in**,
and likewise for #129 vs. the #189/#140/#191 stack.

## What I did not do

No `src/` or test file touched — this worklog entry is the only change. No PR opened
(explicitly a read-only run, consistent with CLAUDE.md's "owner merges" rule — did not
pre-resolve any of the conflicts above myself). All local test-merge branches were
created, inspected, and deleted (`git branch -D`) before finishing; `git status`/`git
log` on `master` confirm no residue. Did not re-run the PR-backlog-size count (#187/#186
already did, and it wasn't the useful axis this time).

## Verification

- `python -m pytest tests/ -q`: same known sandbox gap as 2026-12-05 (`fastapi`,
  `pytest-asyncio`, `scikit-learn` missing from this session's container →
  "Interrupted: 2 errors during collection"). After local-only
  `pip install -r requirements.txt`: **3653 passed, 0 failed** — matches the
  2026-12-05 baseline exactly, no regressions since.
- `master` confirmed untouched before/after (`git status --short` clean, `git log -1`
  unchanged at `d4b487c`) despite the merge experiments above — every test merge was
  on a throwaway local branch, deleted after inspection.
