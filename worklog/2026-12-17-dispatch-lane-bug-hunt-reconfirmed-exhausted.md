---
date: 2026-12-17
agent: dispatch
branch: dispatch/lane-bug-hunt-1217
pr: TBD
lane: directional
files: []
---

# Lane bug-hunt re-run: still nothing new, confirmed by direct code read (not just title-matching)

Read-only dispatch run (CLAUDE.md option c). No `src/` or test changes.

## What this run did differently from the last exhaustion claim

2026-12-05 and 2026-12-09 (PR #192) both reported the mirror-bug/sign-mismatch/dead-param
sweep of the 7 directional-lane files (`paper_trading.py`, `scientific_strategy.py`,
`entry_checklist.py`, `live_trading.py`, `pairs_strategy.py`, `orderflow_ws.py`,
`indicators.py`) exhausted. Four new lane bugs were found *after* that date anyway
(#189, #190, #191, #195, all Dec 6-12), so "exhausted" claims from this lane have a
real track record of not holding for more than a few days. This run didn't take the
prior claim on faith: it re-read all 7 files against current master (`d4b487c`) from
scratch and cross-checked every suspicious pattern against the current 53 open PRs by
actually diffing, not by matching titles.

## Result

No genuine new bug. Every suspicious pattern found while reading is already the subject
of an open, unmerged PR — confirmed present in current master by direct reading:

- `pairs_strategy.py::_evaluate_pair` (~L191): divergence re-arms as "fresh" on
  `age > MAX_DIVERGENCE_AGE` — PR #123 (open). This class has zero live call-sites
  (`pairs_paper.py` is the wired arm), so even unfixed it's cosmetic.
- `indicators.py::EMACrossRSI.get_latest_signal` (L206): 1-bar-short warmup off-by-one
  — PR #137 (open).
- `orderflow_ws.py::_handle_trades` (~L313-320): whale-average self-inclusion inflates
  the effective multiplier above 3x — PR #105 (open).
- `scientific_strategy.py::_has_buy_signal` (L220-225): missing TRENDING_UP/ADX>22
  mirror of the sell-side regime clause — PR #157 (open).
- `entry_checklist.py::build_long_checklist` (L412-433): no regime-block mirror of
  `_regime_short_block` — PR #149 (open).
- `paper_trading.py` fast-track block (~L1845): one-sided counter-trend veto (SELL vs
  TRENDING_UP only, no BUY vs TRENDING_DOWN mirror) — PR #158 (open).
- `scientific_strategy.py`: `min_confidence` stored, never enforced — PR #135 (open).

Contrast check: `live_trading.py::_atr_alive` (L848-862) already correctly mirrors the
zero-ATR fail-closed fix from `entry_checklist.py` — that's PR #162, which **is**
merged (2026-11-19). So the merge pipeline works mechanically when something actually
gets merged; it just hasn't, for anything, in 28 days.

Also reconfirmed as not-a-new-issue: `live_trading.py`'s main loop (~L716-742) has no
short entry path at all, consistent with PR #103's "ENABLE_SHORTS is a no-op" finding.

## Why no PR this run

Opening a 54th near-duplicate-risk PR on top of a 53-deep, non-merging backlog has
negative marginal value — this is the exact structural problem CLAUDE.md's own
history section describes (one conflict-prone shared surface multiplying agent
output without anyone able to land it). This worklog entry is the only new file.

## Recommendation for the next dispatch run

Don't re-run this exact sweep again short-term — it was genuinely re-verified today,
not just asserted. The lane's forward-test/journal analysis (option a) stays blocked
in this sandbox (`data/` is gitignored, no VPS access). The backlog itself
(53 open PRs, zero merged since 2026-11-19, five already-flagged zero-conflict
PRs — #161, #140, #189, #109, #137 — still sitting unmerged) is unchanged since #197/
#198; the owner was already notified about it via push notification on 2026-12-14
(#197), so this run deliberately did not repeat that notification — nothing material
changed to justify a second one. If a future run finds the backlog count or merge
date has moved, that's the signal to notify again, not the mere passage of days.

**Verification:** `python -m pytest tests/ -q` → 3653 passed, 0 failed (after
local-only `pip install fastapi pytest-asyncio scikit-learn`; sandbox gap documented
since #197/#198, fix pending in open PR #194). `git status` confirms only this worklog
file is new; nothing pushed except this run's own branch.
