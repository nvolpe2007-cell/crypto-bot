---
date: 2026-12-07
agent: dispatch
branch: dispatch/fix-entry-signal-persistence-gap
pr: TBD
lane: directional
files: [src/paper_trading.py, tests/test_position_persistence.py]
---

# `pos.entry_signal` was never persisted — every restart silently dropped the real
# entry-time context for any open position, poisoning the journal with placeholders

## Priority checklist, in order

- **(a) Analyze forward-test/paper-trading results** — not executable from this
  sandboxed cloud session, same as every prior dispatch run: `data/` is gitignored
  and absent here (just `data/daily_circuit.json`), no VPS credentials in this
  session.
- **(b) Small, safe, testable improvement** — did this. See below. Not a gate
  change: no `atr_alive` / cost-floor / confidence threshold touched, per
  CLAUDE.md's core principle.
- **(c) Read-only status pass** — skipped. #182/#184/#185/#186/#187/#188 already
  covered the PR-backlog count and merge-order triage repeatedly; #188 (2026-12-05)
  did an exhaustive bug-hunt read of `entry_checklist.py`, `indicators.py`,
  `pairs_strategy.py`, `orderflow_ws.py`, `scientific_strategy.py` and came back
  empty; #189 (2026-12-06) did the same for `live_trading.py` (found the
  `close_long()` concurrent-close race, still open/unmerged). The one lane file
  nobody had yet read end-to-end was `src/paper_trading.py` (2891 lines, excluded
  from #188's sweep for size). Read it fully this run instead of repeating a status
  pass — see finding below.

## The bug

`PaperPosition.entry_signal` (the full `ScientificSignal` captured at entry — RSI,
ADX, ATR, OFI, lead-lag direction/score, regime, funding rate, confidence, size
multiplier, and every sub-score) is never written to
`_save_open_positions()`'s JSON snapshot, and `_load_open_positions()` never sets it
back — the restored `PaperPosition` always gets the dataclass default,
`entry_signal=None`.

This isn't cosmetic. `entry_signal` feeds three places, all silently degraded for
any position that survives a restart (the normal path — VPS deploys restart the
service via `auto_deploy.ps1`, and crash/resume is explicitly designed for, see
`_load_open_positions`'s own docstring and the `[RESUME]` log line):

1. **`_on_trade_closed` → `_diagnose(pos.side, trade.pnl, exit_reason, holding_min, sig)`**
   — with `sig=None` this returns `([], [])`: zero issues, zero positives, no matter
   how the trade actually played out.
2. **The Telegram trade-analysis notification** — `if notifier and sig:` is False, so
   it silently falls back to the bare `send_win`/`send_loss` one-liner instead of the
   full `send_trade_analysis` breakdown (RSI/OFI/regime/funding context at entry).
3. **`_record_to_journal`** — every `... if sig else <placeholder>` field lands on
   its placeholder: `rsi=50.0`, `adx=20.0`, `volume_ratio=1.0`, `atr_pct=1.0`,
   `ofi_score=0.0`, `lead_lag_score=0.0`, `regime_score=0.0`, `funding_rate=0.0`,
   `confidence=0.0`, etc. — written to `trade_journal.csv` as if they were real
   entry-time features. This is the exact table `ml_scorer.py` trains on and
   `calibration.py` calibrates against (per CLAUDE.md's AI-brain section) and that
   `proof_scorecard.py` reads for expectancy/t-stat verdicts — a silent restart mid-
   session quietly injects garbage rows into the data every downstream consumer
   trusts as ground truth, with no error, warning, or visible symptom.

Confirmed empirically: `PaperPosition` (`src/paper_trader.py`) has `entry_signal:
Optional[ScientificSignal] = None` as a real field; `_save_open_positions`
(`src/paper_trading.py`) builds its per-position dict from ~24 named attributes and
`entry_signal` was not among them (the same gap pattern as #159's `liquidation_price`
and #161's `prob_model_version`, both already open/unmerged — checked their diffs
directly to confirm this doesn't overlap and to match their tmp→rename /
try-except-degrade style). `tests/test_position_persistence.py`'s existing 48 tests
cover every other field category (core, trailing-stop, perp, prob-gate, entry-context)
but had none for `entry_signal` — confirms this was a genuine gap, not a
redundant find. Also checked via `gh api search/issues` for "entry_signal" across
this repo's PRs/issues: 0 matches.

## The fix

Added `_signal_to_dict(sig)` / `_signal_from_dict(d)` helpers in `paper_trading.py`:
- `_signal_to_dict`: serializes all 19 `ScientificSignal` fields to a plain JSON-safe
  dict (`Signal` enum → `.value` string); returns `None` for `sig=None`, and
  degrades to `None` (logged, never raises) if serialization fails for any reason.
- `_signal_from_dict`: the inverse, reconstructing a `ScientificSignal` (string →
  `Signal(...)`); returns `None` on missing/malformed input rather than raising, so
  a corrupted or pre-this-fix (key-absent) snapshot still restores the rest of the
  position cleanly — matches the file's existing "degrade, don't crash" pattern
  (see the NaN-sanitization and malformed-cash handling already in this function).
- Wired `'entry_signal': _signal_to_dict(pos.entry_signal)` into the saved dict and
  `entry_signal=_signal_from_dict(p.get('entry_signal'))` into the restored
  `PaperPosition(...)` call.

No gate, sizing, or entry/exit logic touched — purely data that was being dropped is
now carried across a restart.

## What I did not do

Did not touch any cost/EV gate. Did not open a status-pass or backlog-triage PR —
nothing new to add there since #187/#188. Did not attempt to merge any of the 44
open PRs (owner's call per CLAUDE.md's merge-gate rule). Did not fix `#159`'s or
`#161`'s gaps myself (both already have open, unmerged PRs with their own fixes;
touching the same functions here would just add merge-conflict surface for no
benefit — my change is additive and should rebase cleanly once those land in either
order).

## Verification

- 9 new tests in `TestEntrySignalRoundTrip` (full round-trip incl. BUY/SELL signal
  direction, `entry_signal=None` positions, a snapshot written by the *old* code
  with no `entry_signal` key at all, a corrupted/partial `entry_signal` dict, and
  direct `_signal_to_dict`/`_signal_from_dict` round-trip).
- `python -m pytest tests/test_position_persistence.py -q` → **57 passed** (was 48).
- `python -m pytest tests/ -q` → **3662 passed, 0 failed** (master baseline 3653 per
  #186/#188/#189 — net +9 new tests, no regressions, no new failures).
- This session's container again lacked `fastapi`, `pytest-asyncio`, `scikit-learn`,
  `pandas_ta` by default (same sandbox gap #188 flagged on 2026-12-05, still no
  approved setup script on this environment); worked around locally with
  `pip install -r requirements.txt pandas-ta`, not committed.
