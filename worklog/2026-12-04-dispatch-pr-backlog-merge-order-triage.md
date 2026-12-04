---
date: 2026-12-04
agent: dispatch
branch: dispatch/pr-backlog-merge-order-triage
pr: TBD
lane: directional (read-only triage; touches no src/ or test file)
files: []
---

# PR backlog: a concrete merge order, not just a bigger count

## Why this run did something different from the last five status passes

Ran the priority checklist first:
- **(a) Analyze recent forward-test/paper-trading results** — not executable from this
  sandboxed cloud session, same as every prior dispatch run: `data/` is gitignored and
  absent here (no `trade_journal.csv`, no `*_state.json`). That data only exists on the
  VPS, which this session has no credentials for.
- **(b) Small, testable improvement** — skipped deliberately. PRs #182/#184/#185/#186
  (the last three `lane-status-pass` runs, 2026-11-15 through 2026-12-02) all
  independently reached the same conclusion: 40 open PRs, oldest 104+ days, zero review
  throughput — "the bottleneck is review bandwidth, not supply." Opening a 41st
  micro-fix PR into that pile would repeat the thing those three runs explicitly warned
  against, for the same marginal value. Not doing that.
- **(c) Read-only status pass** — did this, but went further than "count is now N" to
  produce something a human reviewer can actually use: a tested, concrete merge order.

## What I built

For every one of the 41 open PRs, pulled `mergeable_state` and the exact file list
(`gh api repos/.../pulls/{n}` and `.../files`), then grouped PRs by shared non-worklog
files. Result: 32 of the 41 PRs cluster into 8 groups that each touch one shared file
(`scientific_strategy.py` ×7, `paper_trading.py` ×6, `live_trading.py` ×6,
`orderflow_ws.py` ×3, `pairs_strategy.py` ×3, `hypothesis_registry.yaml` ×4,
`entry_checklist.py` ×2, `indicators.py` ×2); the other 9 share nothing with any other
open PR.

Every individual PR's `mergeable_state` reads `behind` or `clean` against current
master (only #103 and #129 read `dirty` against master itself). That's misleading in
aggregate: PRs in the same cluster are each mergeable *in isolation*, but merging one
member of a cluster first will push the next one from `behind` to `dirty`, because
they edit nearby lines in the same file. GitHub's per-PR status can't see that; it only
compares one branch against master at a time.

So I tested it directly — locally, on throwaway branches, nothing pushed — by
sequentially `git merge`-ing every PR branch in each cluster onto a scratch branch from
`origin/master`, and recording which merged clean vs. which conflicted:

| cluster (shared file) | clean together | needs manual resolution |
|---|---|---|
| `scientific_strategy.py` (7) | #121, #128, #135, #138, #157 | #101 ↔ #128, #101 ↔ #135 (same docstring/comment region), #121 ↔ #126 (same new-test-class insertion point in `tests/test_scientific_strategy.py`) |
| `paper_trading.py` (6) | #102, #159, #161 | #104, #150, #158 (mutually conflicting in `src/paper_trading.py` / `tests/test_paper_trading.py`) |
| `live_trading.py` (6) | #136, #140, #141, #183 | #103, #129 (these two are already `dirty` against master itself — pre-existing, not an artifact of this clustering) |
| `orderflow_ws.py` (3) | #100, #105, #154 (all 3) | — |
| `pairs_strategy.py` (3) | #123 | #160, #168 (mutually conflicting) |
| `hypothesis_registry.yaml` (4) | #112 | #110, #111, #167 (mutually conflicting — #110/#111 are large overlapping feature PRs, not dispatch micro-fixes) |
| `entry_checklist.py` (2) | #101, #149 | (#101 only conflicts within the *scientific_strategy* cluster above, not here) |
| `indicators.py` (2) | #109, #137 (both) | — |

Combined with the 9 PRs that share no file with any other open PR (#99, #114, #115,
#116, #120, #182, #184, #185, #186), that gives **29 of the 41 open PRs that merge
together with zero conflicts, right now, in a single batch** — verified by actually
merging all 29 branches onto one scratch branch from `origin/master` and running the
full suite: `python -m pytest tests/ -q` → **3761 passed, 0 failed** (vs. 3653 passed,
0 failed on master alone — net +108 new tests, no regressions, no new failures).
(CLAUDE.md's "2 known pre-existing fails" is stale against current master — master
itself now collects at 3653/3653, 0 failed; this isn't new information, #186 already
reported the same 3653 number on 2026-12-01.)

The 29-branch merge list (in a safe order):
```
dispatch/fix-scientific-strategy-ofi-min-wiring            (#121)
dispatch/fix-scientific-strategy-stale-position-size-docs  (#128)
dispatch/fix-scientific-strategy-min-confidence-dead-param (#135)
dispatch/scientific-strategy-dead-code                     (#138)
dispatch/fix-scientific-strategy-trending-up-buy-mirror    (#157)
dispatch/fix-dual-direction-probe-noop                     (#102)
dispatch/fix-liquidation-price-persistence-gap             (#159)
dispatch/fix-prob-model-version-persistence-gap            (#161)
dispatch/live-trading-min-confidence-comment               (#136)
dispatch/fix-close-long-notifier-equity-excludes-other-positions (#140)
dispatch/fix-candle-refresher-timeout-regime-cache         (#141)
dispatch/fix-live-trading-equity-curve-ignores-other-positions   (#183)
dispatch/fix-cvd-trend-sign-semantics                       (#100)
dispatch/fix-whale-average-self-inclusion                   (#105)
dispatch/fix-orderflow-ws-spread-pct-scale-mismatch         (#154)
dispatch/fix-pairs-strategy-divergence-rearm                (#123)
feat/gex-dealer-exposure-walls                               (#112)
dispatch/entry-checklist-missing-regime-long-block           (#149)
fix/supertrend-atr-warmup-nan                                 (#109)
dispatch/fix-ema-cross-rsi-warmup-off-by-one                  (#137)
stockbot-orb-alerts                                            (#99)
feat/real-money-ledger                                        (#114)
research/trend-signal-risk-reward                              (#115)
research/perfect-indicator-search                              (#116)
feat/micro-maker-forward-arm                                   (#120)
dispatch/lane-status-pass-1115                                 (#182)
dispatch/lane-status-pass-1130                                 (#184)
dispatch/lane-status-pass-1201                                 (#185)
dispatch/lane-status-pass-1202                                 (#186)
```
If the owner (or a future authorized agent) merges GitHub's "Merge" button on each of
these 29 PRs in roughly this order (clusters grouped together, worklog-only PRs
anywhere), none of them should need manual conflict resolution against each other —
only normal GitHub auto-merge of independent hunks. The remaining 12 (#101, #103, #104,
#110, #111, #126, #129, #150, #158, #160, #167, #168) genuinely need a human (or an
explicitly-authorized agent with permission to force-push another agent's branch) to
pick one version and resolve the rest — that's real editorial work, not mechanical.

## What I did not do

Did not push any branch, open a PR touching another agent's branch, or force-update
anything — all merge testing above was local-only, on throwaway branches, deleted
before this run ended. Did not touch `master`. Did not open a 41st micro-fix PR. The
only new file this run adds is this one.

## Verification

- `python -m pytest tests/ -q` on `origin/master` unchanged: 3653 passed, 0 failed.
- `python -m pytest tests/ -q` on the 29-branch combined scratch merge: 3761 passed,
  0 failed.
- All conflict/no-conflict claims above are from actual `git merge` attempts, not
  inference from `mergeable_state` (which is per-PR-vs-master only and doesn't see
  cross-PR conflicts).
