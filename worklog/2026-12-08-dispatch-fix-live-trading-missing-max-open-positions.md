---
date: 2026-12-08
agent: dispatch
branch: dispatch/fix-live-trading-missing-max-open-positions
pr: TBD
lane: directional
files: [src/live_trading.py, tests/test_live_trading.py]
---

# `live_trading.py`'s real-money entry path had no cap on concurrent open positions

## Priority checklist, in order

- **(a) Analyze forward-test/paper-trading results** — not executable from this
  sandboxed cloud session, same as every prior dispatch run: `data/` is gitignored
  and absent here, no VPS credentials in this session.
- **(b) Small, safe, testable improvement** — did this. See below. This is a new
  gate being *added*, not a threshold being loosened — explicitly allowed by
  CLAUDE.md's core principle (only loosening `atr_alive`/cost-aware filters is
  forbidden).
- **(c) Read-only status pass** — skipped. #182/#184/#185/#186/#187/#188 already
  covered the PR-backlog count and merge-order triage repeatedly; #188
  (2026-12-05) exhaustively read `entry_checklist.py`, `indicators.py`,
  `pairs_strategy.py`, `orderflow_ws.py`, `scientific_strategy.py` and came back
  empty; #189 (2026-12-06) did the same for `live_trading.py` and found the
  `close_long()` race; #190 (2026-12-07) did the same for `paper_trading.py` and
  found the `entry_signal` persistence gap. All seven lane files have now had an
  exhaustive single-file read. This run took a different angle instead of
  re-reading any one file: a cross-file comparison of *which* of
  `entry_checklist.py`'s checks `paper_trading.py` actually routes every entry
  through, versus which of those same checks `live_trading.py`'s real-money path
  runs. That comparison is what #155 (merged) and #150/#129/#141 (open) already
  came from — this run continues that same vein one check further.

## The bug

`entry_checklist.build_long_checklist()` / `build_short_checklist()` list 15+ hard
checks, with `_max_positions` listed **first** in both:

```python
def _max_positions(ctx: CheckContext):
    if ctx.open_positions_count >= ctx.max_open_positions:
        return False, f"at max ({ctx.open_positions_count}/{ctx.max_open_positions})"
    return True, f"{ctx.open_positions_count}/{ctx.max_open_positions}"
```

`paper_trading.py` wires this from `config.yaml`'s `risk.max_open_positions`
(default 4, env-overridable via `MAX_OPEN_POSITIONS`) and passes it into every
`Checklist.evaluate(...)` call before an entry.

`live_trading.py` never ran this check, or anything equivalent. Its LONG ENTRY
gate (`run_live_trading_session`'s per-symbol loop) only checks:

```python
if (sig.is_buy and pos is None and sig.confidence >= LIVE_MIN_CONFIDENCE
        and not killed and not daily_loss_halted):
    ...
```

`pos is None` only checks whether *that one symbol* already has an open position —
it does nothing to cap how many *different* symbols can be open simultaneously.
Confirmed directly: `self.positions: Dict[str, LivePosition]` (per-symbol dict) is
read in exactly one place outside this entry check, `get_summary()`'s status dict
(`'open_positions': len(self.positions)`) — purely cosmetic, never compared
against a limit anywhere in the file. With enough symbols in the configured list
clearing confidence/ATR/sentiment at the same tick, a real-money run could open an
unbounded number of concurrent positions, each eating margin/cash with no
portfolio-level cap — exactly the kind of risk control a live, real-money path
should never be missing, regardless of how rarely it would actually trigger.

Confirmed this isn't dead-param plumbing that already exists elsewhere:
`start_live_session()`'s `risk_cfg` parameter (which *would* carry
`config.yaml`'s `risk:` section, same dict paper reads `max_open_positions` from)
is accepted but never used — and separately, `bot.py._run_live_mode()` builds its
own local `risk_cfg = self.config.get('risk', {})` and never passes it into
`run_live_trading_session()` either. Both are genuinely dead on the current code
path, not a wiring I could reuse without a cross-lane edit into `bot.py` (not in
this lane). Left both dead params untouched rather than touch `bot.py` — fixing
them would be a separate, `bot.py`-lane change and isn't needed to close this gap:
`live_trading.py` already has two other self-contained env-var-driven safety
checks of exactly this shape (`max_daily_loss` from `MAX_DAILY_LOSS`,
`enable_shorts` from `ENABLE_SHORTS`), so the new check follows that file's own
established convention rather than reaching into `bot.py`'s config plumbing.

Not covered by any currently-open PR (checked titles of all 45; closest are #149
and #155, both about different checklist checks — `_regime_short_block` and
`_atr_alive` respectively, not `_max_positions`).

## The fix

- Added `max_open_positions = int(os.getenv('MAX_OPEN_POSITIONS', 4))` next to
  `run_live_trading_session`'s other env-driven risk knobs (`max_daily_loss`,
  `enable_shorts`) — same env var name and same default (4) paper's
  `risk.max_open_positions` fallback uses, so an operator who already sets
  `MAX_OPEN_POSITIONS` for paper gets matching live behavior for free.
- Added `_max_open_positions_ok(open_count, max_positions) -> bool`, a pure
  standalone helper mirroring `entry_checklist._max_positions`'s veto condition
  exactly (`open_count < max_positions`), following the same "small testable
  mirror function" pattern `_atr_alive`/`_kill_switch_engaged`/
  `_daily_loss_halted` already use in this file rather than wiring the full
  `Checklist`/`CheckContext` machinery (which needs many more inputs — spread,
  VPIN, session verdict — this file doesn't collect today; a full port is a much
  larger, riskier change than one gate).
- Wired it as the **first** check inside the LONG ENTRY block, matching
  `_max_positions`'s position as the first hard check in both
  `build_long_checklist()` and `build_short_checklist()`.
- Updated the module docstring's "Safety guarantees" list to mention it, same as
  the existing daily-loss-breaker/min-confidence entries there.
- `ENABLE_SHORTS` currently has no actual short-entry code path (per open PR
  #103, "warn when ENABLE_SHORTS=true has no effect") — only the LONG ENTRY site
  exists today, so only one call site needed the guard.

No gate was loosened; no threshold, confidence, or sizing logic was touched.

## What I did not do

Did not touch `bot.py` or `config.yaml` (cross-lane; the dead `risk_cfg`
plumbing there is a separate, smaller follow-up if someone wants
`MAX_OPEN_POSITIONS` driven from `config.yaml` instead of its own env var — not
needed to close today's gap, and not worth the cross-lane edit for a file that
already has its own env-var convention). Did not attempt to wire the full
`entry_checklist.Checklist` into `live_trading.py` — a much larger change
(needs spread/VPIN/session-verdict plumbing live doesn't collect yet) that
belongs as its own deliberate project, not a one-tick dispatch run. Did not open
a status-pass or backlog-triage PR — nothing new to add there since #187/#188.
Did not attempt to merge any of the 45 open PRs (owner's call per CLAUDE.md's
merge-gate rule).

## Verification

- 4 new tests in `TestMaxOpenPositionsOk`: below cap passes, at cap blocks, above
  cap blocks (defensive — must never fail open), cap-of-one edge case.
- `python -m pytest tests/test_live_trading.py -q` → **113 passed** (master
  baseline for this file is 109; #189's still-unmerged close_long race-guard PR
  separately adds 3 more on its own branch — the two branches are independent
  and both net-additive, no overlap).
- `python -m pytest tests/ -q` → **3657 passed, 0 failed** (master baseline 3653
  per #186/#188/#189/#190 — net +4 new tests, no regressions, no new failures).
- This session's container again lacked `fastapi`, `pytest-asyncio`,
  `scikit-learn`, `pandas_ta` by default (same sandbox gap #188 flagged on
  2026-12-05, still no approved setup script on this environment); worked around
  locally with `pip install -r requirements.txt pandas-ta`, not committed.
