---
date: 2026-12-11
agent: dispatch
branch: dispatch/claude-md-stale-claims-fix
pr: TBD
lane: directional (doc-only; touches CLAUDE.md, not src/)
files: [CLAUDE.md]
---

# CLAUDE.md had two stale/inaccurate claims — corrected both, no code changed

## Priority checklist, in order

- **(a) Analyze forward-test / paper-trading results** — not executable from this sandboxed
  cloud session, same as every prior run: `data/` is gitignored and absent here (no
  `trade_journal.csv`, no `*_state.json`, no VPS credentials in this session).
- **(b) Small, safe, testable improvement to the directional pipeline** — before defaulting to
  a doc fix, checked for new bugs beyond the 2026-12-05 exhaustive scan (`dispatch/lane-bug-hunt-
  exhausted-env-deps-gap`, which read all 5 core lane files end-to-end and found zero new issues
  matching known bug *shapes*). Didn't find anything new in that class either. What I did find,
  while investigating CLAUDE.md's "buy/hold spread … not applied to the directional side" claim
  (see below), was that the claim itself is wrong — the mechanism already exists. Fixing *that*
  is lower-risk and higher-leverage than shipping another narrow behavioral tweak into an
  48-PR-deep unmerged backlog, so that's what this run shipped instead of a src/ change.
- **(c) Read-only status pass** — explicitly NOT another repeat of the PR-backlog count
  (#182/#184/#185/#186/#187/#192/#193 already did that repeatedly; checked current mergeable_state
  for all 45+ open lane PRs this run — no new `dirty` ones in the directional lane; `#110`/`#111`
  are `dirty` but touch only `src/orderflow_indicator.py`/research files, not my 7 lane files, so
  left alone per the lane rule).

## What was actually wrong

1. **`CLAUDE.md`'s coordination rule 4** said to expect "2 known pre-existing fails" when
   running `pytest`. This has been flagged as stale by multiple runs going back to at least
   2026-06-18 (`WORKLOG.md` entries for PRs #17/#18/#19/#21 all independently note the 2
   pre-existing fails "were not reproduced" / "no longer present on current master") and as
   recently as the 2026-10-15 and 2026-12-05 dispatch worklogs — but nobody had actually edited
   the line, each run deferred it to "whoever next touches CLAUDE.md." Verified again this run:
   fresh `pip install -r requirements.txt` + `python -m pytest tests/ -q` → **3653 passed, 0
   failed**. Rewrote the line to state the suite is green and to document the *actual* trap a
   fresh sandboxed session hits instead (missing `fastapi`/`pytest-asyncio`/`scikit-learn` causes
   a `pytest` collection error that looks like "tests broken," not 2 individual test failures —
   this exact gap was root-caused by the 2026-12-05 run).

2. **CLAUDE.md's SSRN-scan section, point 2** claimed the buy/hold-spread cost mitigation
   (strict entry, loose/confirmed exit, so positions aren't churned at signal boundaries) "is
   not applied to the directional side." Checked `src/paper_trading.py`'s SIGNAL EXIT LONG/SHORT
   branches (~line 2228 on): `SIGNAL_EXIT_STREAK = 2` already requires 2 consecutive opposing-
   signal bars before a signal-driven exit closes a position, while `git log -S` confirms this
   landed 2026-06-15 — three months *before* the 2026-09-10 SSRN scan that wrote the "not
   applied" claim. So it wasn't a case of the code catching up after the doc was written; the
   doc was wrong when it was written, or the author meant something narrower (a magnitude-
   threshold spread, not a bar-count debounce) and didn't say so. Corrected the doc to describe
   what's actually there, and to flag the one real gap precisely (ATR-based SL/TP exits are
   correctly NOT debounced — don't let a future run "fix" that by mistake, that would be a
   regression).

No `src/` or test file touched; `python -m pytest tests/ -q` reconfirmed 3653 passed, 0 failed
both before and after the edit (the edit can't affect test behavior — it's prose only). Pushed
on a branch, PR opened per CLAUDE.md rule 1, not pushed to master.
