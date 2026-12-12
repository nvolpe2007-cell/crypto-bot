---
date: 2026-12-12
agent: dispatch
branch: dispatch/fix-global-funding-drawdown-keyerror
pr: see PR link in this run's output
lane: directional (src/paper_trading.py, tests/test_paper_trading.py only)
files: [src/paper_trading.py, tests/test_paper_trading.py]
---

# `src/paper_trading.py` finally read end-to-end — found a real KeyError in the global funding kill-switch

## Priority checklist, in order

- **(a) Analyze forward-test / paper-trading results** — not executable: `data/` is
  gitignored and absent in this sandboxed session (no `trade_journal.csv`, no
  `*_state.json`), same as every prior run.
- **(b) Small, safe, testable improvement** — this entry. See below.
- (c) not needed this run.

## What prompted this run

Read `WORKLOG.md` + `worklog/` before starting. Five of six lane files
(`entry_checklist.py`, `indicators.py`, `pairs_strategy.py`, `orderflow_ws.py`,
`scientific_strategy.py` — 2026-12-05) plus `live_trading.py` (2026-12-09) have each
already been read end-to-end for the mirror-bug/sign-mismatch/dead-param/
persistence-gap/concurrency-race class of defect and came back exhausted.
`src/paper_trading.py` (2891 lines, one ~2140-line function) was explicitly the one
lane file never given that full-pass treatment — 2026-12-09's run only spot-checked
`_sltp_watcher` and the save/load-positions code. That's the gap this run closes.

## Finding: `_merge_funding_state`'s global drawdown guard, `src/paper_trading.py`
(was line 777, now wrapped in `_global_funding_total_pnl`)

`FUNDING_ARB_GLOBAL_MAX_DRAWDOWN` is the master kill-switch guard CLAUDE.md
documents under Risk controls: "when the 3 arms' combined net breaches it, the
merge loop engages the master kill." The code read:

```python
_gtot = (st['funding_arb'].get('total_pnl', 0.0)
         + st['funding_arb_majors'].get('total_pnl', 0.0)
         + st['funding_arb_kraken'].get('total_pnl', 0.0))
```

`st['funding_arb']` is only ever set a few lines earlier, conditionally:
`if _funding_arb_sim is not None: st['funding_arb'] = _funding_arb_sim.get_summary()`.
`_funding_arb_sim` stays `None` unless `FUNDING_ARB_AGGRESSIVE_ENABLED=1` — and the
documented **default is `0`** (the aggressive arm is quarantined). `src/state.py`'s
`read_state()` returns `{'status': 'starting', 'last_update': None}` on a
missing/unreadable `data/state.json` — no `funding_arb` key. So: fresh deploy, or an
operator who wipes `data/state.json`, with the aggressive arm at its documented
default and `FUNDING_ARB_GLOBAL_MAX_DRAWDOWN` set `>0` (i.e. opting into this exact
safety feature) → `KeyError` on the very first `_merge_funding_state` cycle, every
65s, forever — caught by the function's own broad `except Exception as _exc:
logger.warning(...)`, so the guard just never evaluates and nothing else ever
surfaces it beyond one repeating warning log line. `majors`/`kraken` are written
unconditionally a few lines above this block in the same function, so they were never
at risk — only the aggressive arm's conditional key was.

Confirmed not covered by any of the 7 currently-open PRs that touch this file (#190,
#159, #161, #158, #150, #102, #104 — none touch `_merge_funding_state`). Confirmed
not a gate-loosening change per CLAUDE.md's core principle — the opposite: it makes
an existing risk control actually run instead of silently no-op'ing.

**Fix**: extracted `_global_funding_total_pnl(st: dict) -> float` as a small,
testable, module-level pure function (same pattern as `_funding_extreme_blocks` in
PR #104) that uses `st.get(key, {})` for all three arms instead of `st[key]`, so a
missing arm (never run) contributes `0.0` instead of raising. 4 new unit tests
(`TestGlobalFundingTotalPnl`): all-present, aggressive-key-absent, fresh/wiped-state
shape exactly as `read_state()` returns it, and all-empty-dicts. No change to when/how
the kill actually engages once `_gtot` is computed correctly — purely the computation.

## How this was found

A background fork did the full 2891-line read (chunked `Read` calls, cross-referenced
against `gh api .../pulls` for all 49 open PRs) looking for the same bug shapes the
other lane files were hunted for. It reported exactly one high-confidence finding;
I independently re-traced the code path (`paper_trading.py` lines around the funding
wiring + `src/state.py`'s `read_state`/`write_state`) myself before accepting it, since
this feeds a safety-critical path. No other new findings — the fork's sweep covered
the `PaperPosition` field-by-field persistence check, LONG/SHORT entry/exit symmetry,
and the funding-arb wiring/heartbeat/account-report sections; everything else it
flagged as suspicious already resolved to one of the 7 open PRs against this file.

## Verification

- `python -m pytest tests/test_paper_trading.py -q`: 85 passed (81 pre-existing + 4
  new), 0 failed.
- `python -m pytest tests/ -q`: this sandbox hit the same known collection gap
  CLAUDE.md now documents (fastapi/pytest-asyncio/scikit-learn missing) — after
  `pip install -r requirements.txt`, **3657 passed, 0 failed** (3653 baseline + 4 new
  tests, matching the 2026-12-09 and 2026-12-11 baselines exactly, no regressions).
- `master` untouched; all work on `dispatch/fix-global-funding-drawdown-keyerror`.

## What I did not do

Did not touch anything outside `src/paper_trading.py` / `tests/test_paper_trading.py`.
Did not attempt to resolve any of the 49 open PRs' conflicts or re-triage the backlog
(#182–#194 already cover that ground thoroughly). Did not loosen any entry gate.
