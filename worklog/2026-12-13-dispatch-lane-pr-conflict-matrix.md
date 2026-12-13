---
date: 2026-12-13
agent: dispatch
branch: dispatch/lane-pr-conflict-matrix-1213
pr: TBD
lane: directional
files: []
---

# Directional-lane PR conflict matrix, fully pairwise-tested (32 open PRs)

Read-only run (CLAUDE.md option c). Forward-test analysis (option a) stayed blocked —
`data/` is gitignored and absent from this cloud sandbox, no VPS access. A fresh
mirror-bug/sign-mismatch/dead-param sweep (option b) wasn't repeated: that class was
already called exhausted for all 7 lane files across 2026-12-05 (`src/live_trading.py`
excepted) and 2026-12-09 worklogs (#182/#188/#192), and this run independently confirmed
it by cross-checking the `buy/hold spread` claim PR #194 is about to fix in `CLAUDE.md`
(it's already implemented via `SIGNAL_EXIT_STREAK` — not a new gap).

So instead: an open-backlog follow-up. PR #187 (2026-12-09) computed a merge-order
cluster map for the 41 PRs open *that day*, finding 29/41 merge clean together. Today
there are **50 open PRs**, 9 more than #187 saw, and the last actual merge to `master`
was 2026-11-20 — 23 days of dispatch output has piled up with no further landings.
#187's map is now stale for the lane by those 9 new PRs, and it only tested *chained*
merges (A then B then C…), which can hide or manufacture false conflicts depending on
order. This run isolates exactly which **pairs** of lane PRs conflict, independent of
order, for the 32 currently-open PRs that touch the 7 lane files.

## Method

- All 32 PRs touching `src/{paper_trading,scientific_strategy,entry_checklist,
  live_trading,pairs_strategy,orderflow_ws,indicators}.py` identified via
  `gh api .../pulls/{n}/files` against the full open-PR list (50 PRs).
- Confirmed first: every one of the 32 is individually `mergeable: true` against
  current `master` (`behind`, not `dirty`) — i.e. **zero lane PRs are stuck against
  master today**. The only two repo-wide PRs showing real `dirty` state against
  master (#110, #111) touch `src/orderflow_indicator.py` / `research/
  hypothesis_registry.yaml` / `pine/` — outside this lane's files per `WORKLOG.md`'s
  lane map, so left alone (would be a cross-lane edit).
- For each file with >1 open PR touching it, tried every pairwise combination in a
  disposable local clone (`git merge upstream/master` + PR A, then PR B; abort and
  retry for every unordered pair; nothing pushed, nothing force-updated, `master`
  untouched throughout). Verified clean via `git status` before/after.

## Result: the pairwise conflict matrix

**`src/paper_trading.py`** (8 open PRs: #102, #104, #150, #158, #159, #161, #190, #195)
- `{102, 104, 150, 158, 195}` are a **mutually-conflicting cluster** — all 10 pairs
  inside it conflict, always in `tests/test_paper_trading.py` (same append point at
  end of file) and additionally in `src/paper_trading.py` itself for the pairs that
  both touch the EXIT LONG/SHORT block (`102↔150`, `102↔158`, `150↔158`).
- `{159, 190}` conflict with each other only (both append a new field to the same
  position-serialization dict in `_save_open_positions`/`_load_open_positions`) —
  unsurprising, since both are persistence-gap fixes for the same save/load pair.
- **#161 conflicts with nothing** — compatible with all 7 of the others. Safe to
  merge any time.

**`src/live_trading.py`** (8 open PRs: #103, #129, #136, #140, #141, #183, #189, #191)
- Conflicting pairs: `103↔129`, `103↔141`, `103↔191`, `129↔136`, `129↔183`,
  `129↔191`, `136↔191`.
- **#140 and #189 conflict with nothing** — both touch `close_long()` but at
  different, non-overlapping spots; safe to merge any time, together or separately.
- #129 is the most contested node (4 of its 7 possible pairs conflict) — it's the
  largest diff in the group (touches `entry_checklist.py` + `live_trading.py` +
  `orderflow_ws.py` — it ports paper's signal-exit debounce to the real-money path).

**`src/scientific_strategy.py`** (7 open PRs: #101, #121, #126, #128, #135, #138, #157)
- Only 3 conflicting pairs out of 21 possible: `101↔128`, `101↔135` (both touch the
  same doc/comment region #101 also touches), `121↔126` (test-file append point).
  The other 18 pairs are clean — this file's backlog is in much better shape than
  `paper_trading.py`/`live_trading.py`.

**`src/pairs_strategy.py`** (3 open PRs: #123, #160, #168) — all 3 pairs conflict
(small file, all three append near the same `should_exit`/divergence-tracking area).

**`src/orderflow_ws.py`** (5 open PRs: #100, #103, #105, #129, #154) — the only
conflict inside this group is `103↔129`, already counted under `live_trading.py`
above (both PRs touch `orderflow_ws.py` too, but the actual conflicting hunk is in
`live_trading.py`). #100, #105, #154 are clean against everything in this set.

**`src/entry_checklist.py`** (4 open PRs: #101, #103, #129, #149) — same story:
the only conflict is `103↔129` (already counted), already-touched file. #149 is
clean against all three others.

**`src/indicators.py`** (2 open PRs: #109, #137) — clean, no conflict.

## What this means for merge order

Nothing here is "real editorial work" in the sense #187 meant for the two PRs it
flagged as genuinely needing a human (#110/#111, outside this lane). Every conflict
above is the same mechanical shape #193 (2026-12-10) found and fixed for #103/#129's
*master*-conflicts: parallel dispatch runs independently adding a test class, or a
new field, at the same insertion point in the same file. The difference is these are
PR-vs-PR, not PR-vs-master, so unlike #193's fix, **resolving them now by pushing a
merge commit into one PR's branch would mean baking in content from a sibling PR the
owner hasn't reviewed or decided to keep — that's the owner's call, not something to
preempt.** The actionable takeaway is sequencing, not code changes:
- Merge the never-conflicting PRs first, any time, in any order: **#161, #140, #189,
  #109, #137**, plus (within their own backlog) the 18 clean pairs in
  `scientific_strategy.py` and the 3 clean ones in `orderflow_ws.py`/
  `entry_checklist.py` noted above.
- For each conflicting cluster (`paper_trading.py`'s `{102,104,150,158,195}`,
  `live_trading.py`'s `103/129/136/141/183/191` web, `pairs_strategy.py`'s all-3),
  merge one PR from the cluster, then have the next PR's branch rebase/re-merge
  `master` (now containing the first fix) before its own merge — ordinary GitHub
  conflict resolution at merge time, not a special fix.

## Why this keeps happening

8 of `paper_trading.py`'s 8 open PRs and 8 of `live_trading.py`'s 8 are dispatch-
authored, opened across roughly six weeks, each starting from whatever `master` was
at the time — so every one of them was written without seeing its siblings. This
is the same root cause #187 named: **review/merge bandwidth, not analysis, is the
bottleneck.** Continuing to generate more small fixes against these two specific
files (`paper_trading.py`, `live_trading.py`) adds to an already near-fully-connected
conflict graph faster than any single run can resolve it. Worth a human decision:
either batch-review+merge the existing backlog in these two files before more land,
or accept that every new one will need a manual rebase against whichever of its
seven siblings gets merged first.

## What changed

One new file: this worklog entry. No `src/` or test file touched, no branch force-
updated, no PR merged or pushed to except this run's own new branch.

## Test plan

- [x] `python -m pytest tests/ -q` on `origin/master`, after local-only
      `pip install fastapi pytest-asyncio scikit-learn` (known sandbox gap, still
      undocumented as of this run's start — see PR #194, not yet merged): **3653
      passed, 0 failed**. Matches the documented baseline exactly.
- [x] All 32 branches fetched and all merge experiments run on disposable local
      branches (`lane-scratch`, `pairtest`) in a separate clone; `git status` on the
      real working tree in this session confirms nothing there changed; no `push`
      to any remote branch other than this run's own `dispatch/lane-pr-conflict-
      matrix-1213`.
