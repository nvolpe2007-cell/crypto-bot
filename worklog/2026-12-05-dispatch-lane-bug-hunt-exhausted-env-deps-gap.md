---
date: 2026-12-05
agent: dispatch
branch: dispatch/lane-bug-hunt-exhausted-env-deps-gap
pr: TBD
lane: directional (read-only; no src/ or test file touched)
files: []
---

# Lane bug-hunt came back empty — and a sandbox dependency gap that was silently breaking `pytest`

## Priority checklist, in order

- **(a) Analyze forward-test / paper-trading results** — not executable from this
  sandboxed cloud session, same as every prior run: `data/` is gitignored and absent
  here (no `trade_journal.csv`, no `*_state.json`). No VPS credentials in this session.
- **(b) Small, safe, testable improvement** — attempted a genuine new bug hunt (see
  below) rather than defaulting straight to (c). Came back empty.
- **(c) Read-only status pass** — this entry, but deliberately *not* a repeat of the
  PR-backlog count (#182/#184/#185/#186 already did that four times; #187 on 2026-12-04
  already produced a concrete tested merge order for 29 of the 41 then-open PRs — no new
  information to add there today). Two things below are genuinely new.

## 1. The lane's "obvious mirror-bug" class looks exhausted

Before writing anything, cross-referenced the full current list of 29 open directional-lane
PRs (#100–#187) by title/body, then read `src/entry_checklist.py` (457 lines),
`src/indicators.py` (273), `src/pairs_strategy.py` (214), `src/orderflow_ws.py` (365), and
`src/scientific_strategy.py` (437) end-to-end — all five, not a sample — specifically
checking for: long/short or buy/sell asymmetry, constructor params stored but never wired
into decision logic, sign/unit mismatches between a function's return and its callers'
expectations, stale-state/cache paths, and warm-up/off-by-one windows (the exact bug
*shapes* prior runs have been finding).

Result: every suspicious spot found matches an already-open PR exactly (#149, #109, #137,
#160, #123, #100, #105, #154, #157, #121, #126) — confirming master still carries each of
those bugs (fixes are unmerged), but producing **zero new findings**. All other scoring/veto
logic checked for asymmetry (RSI/OFI/regime/funding tiers in `scientific_strategy.py`, the
CRASH hard-block, direction tie-breaks) is correctly symmetric. This is a meaningful negative
result, not a shallow pass — worth recording so a future run doesn't redo the same exhaustive
read expecting different results. What's left to find (if anything) in this lane likely needs
either runtime/trade-journal evidence (unavailable here) or materially deeper semantic
analysis than a single-pass full read affords — not more of the same scan.

Per CLAUDE.md's core principle, explicitly excluded "this gate is too strict" as a candidate
class — only genuine behavior-vs-intent mismatches were in scope, and none survived.

## 2. Sandbox gap: this session's container was missing 3 required deps, and it silently broke `pytest`

Ran `python -m pytest tests/ -q` as required before finishing and got **collection errors**,
not the expected "2 known pre-existing fails" (itself already stale per #186 — master
collects at 3653/3653 clean). Root cause: this session's container had none of `fastapi`,
`pytest-asyncio`, or `scikit-learn` installed, despite all three being pinned in
`requirements.txt`. Each failure mode was different and non-obvious:

- **`fastapi` missing** → `ImportError` while collecting `tests/test_bot_main.py` /
  `tests/test_dashboard.py` → pytest aborts the *entire run* ("Interrupted: 2 errors during
  collection"), not just those two files. Zero tests execute, which could easily be
  misreported as "tests don't collect, lane broken" when it's actually just a missing
  package in this particular session's image.
- **`pytest-asyncio` missing** → every `async def test_*` in `tests/test_task_supervisor.py`
  (13 tests) fails with "async def functions are not natively supported," not a `SKIPPED` —
  looks like 13 new regressions if you don't check the cause.
- **`scikit-learn` missing** → `src/calibration.py` fails open by design
  (`"[CALIB] scikit-learn unavailable, calibration disabled"`) rather than erroring, so
  `tests/test_calibration.py`'s isotonic-regression assertions fail outright (6 tests).

After `pip install -r requirements.txt` in this session (not committed — a local fix only),
the suite matches the expected baseline exactly: **3653 passed, 0 failed**. No code bug here;
this is purely a container/image gap for this environment.

**Tried to fix it permanently**: proposed adding a `setup_script`
(`pip install -r requirements.txt` in the `crypto-bot` checkout) to this session's cloud
environment (`mtsm`) via `update_environment`, so future dispatch runs on the same environment
don't need to rediscover this. The call was refused: it requires a human to approve the exact
script in an interactive approval prompt, and this is an unattended scheduled run with nobody
present. **Action for the owner**: next time this routine is triggered with "Run now" (or in
any interactive session on the `mtsm` environment), approve that setup-script addition when
prompted, or add it directly under that environment's settings — `pip install -r
requirements.txt` run once at container build time, idempotent, no secrets.

## What I did not do

Did not open a 30th micro-fix or a 6th status-pass PR. No `src/` or test file was touched —
this worklog entry is the only change. Did not push to `master`. Did not attempt to merge any
of the 42 open PRs myself (that's the owner's call per CLAUDE.md's merge-gate rule) — #187
already left a tested, concrete merge order for 29 of them; nothing new to add there.

## Verification

- `python -m pytest tests/ -q` (after local-only `pip install -r requirements.txt` to work
  around this session's missing deps): **3653 passed, 0 failed**.
- Confirmed via `gh api repos/.../pulls` that all 29 "already covered" issue numbers cited
  above are real currently-open PRs with matching titles, not assumed from memory.
