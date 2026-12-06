---
date: 2026-12-06
agent: dispatch
branch: dispatch/fix-close-long-concurrent-close-race
pr: TBD
lane: directional
files: [src/live_trading.py, tests/test_live_trading.py]
---

# `close_long()` had no guard against two coroutines closing the same position at once

## Priority checklist, in order

- **(a) Analyze forward-test/paper-trading results** — not executable from this sandboxed
  cloud session, same as every prior dispatch run: `data/` is gitignored and absent here,
  no VPS credentials in this session.
- **(b) Small, safe, testable improvement** — did this. See below. Not a gate change: no
  `atr_alive` / cost-floor / confidence threshold touched, per CLAUDE.md's core principle.
- **(c) Read-only status pass** — skipped. #182/#184/#185/#186/#187/#188 already covered
  the PR-backlog count and the merge-order triage four-plus times over; #188 (2026-12-05)
  already did an exhaustive bug-hunt read of `entry_checklist.py`, `indicators.py`,
  `pairs_strategy.py`, `orderflow_ws.py`, `scientific_strategy.py` and came back empty.
  Repeating any of that would add no new information. The two lane files that hadn't had
  that same end-to-end treatment yet were `src/paper_trading.py` (2891 lines) and
  `src/live_trading.py` (1063 lines) — went looking there instead.

## The bug

`LiveTrader.close_long()` (`src/live_trading.py`) is called from two independent asyncio
tasks that both read `self.positions` and can each decide the same symbol should close in
the same window:

- `_sltp_watcher()` — runs every 1s, closes on a stop-loss/take-profit price cross.
- the main tick loop — runs every `EVAL_INTERVAL` (2s), closes on a reversed strategy signal.

Both call `pos = self.positions.get(symbol)` → not-None → `await
self.exchange.create_order(...)`. The position is only removed from `self.positions`
*after* that order confirms (several awaits later). Because both are separate asyncio
tasks, either can pass its own "position still open" check before the other's
`create_order()` call resolves and deletes it — asyncio only guarantees no *mid-statement*
preemption, not that one task's entire async function finishes before another starts.

Reproduced directly (`asyncio.gather()` of two `close_long()` calls on the same symbol,
with a delayed `create_order` mock to force the interleaving): **the exchange's
`create_order` was invoked twice** — i.e. two real sell orders submitted for one
position — and the second caller's `del self.positions[symbol]` then raised
`KeyError`, since the first caller had already deleted it. In production that `KeyError`
is swallowed by the main loop's generic `except Exception` handler (silently logged), so
the operator would see at most a stray log line, not a clear signal that Kraken was sent
two sell orders for the same position. Depending on fill/margin conditions this could
leave an unintended short exposure or a rejected second order — either way, not something
a real-money execution path should ever attempt.

Not covered by any currently-open PR (checked titles of all 43).

## The fix

Added `self._closing: set` to `LiveTrader`, checked/set at the top of `close_long()` and
released in a `finally` (so a failed order, a `CircuitBreakerOpen`, or a normal success all
release it). A second concurrent call for the same symbol now returns `None` immediately
instead of submitting a duplicate order. Split the order-placement half of `close_long()`
from the fill-verification/accounting half (`_finish_close()`) only to keep the guarded
section minimal — no behavior change to the verification/accounting logic itself, which is
untouched line-for-line.

Three new tests in `TestCloseLongConcurrencyGuard`:
- Two concurrent `close_long()` calls on the same position → exactly one `create_order`
  call, exactly one real `Trade` returned, the other call returns `None`, no `KeyError`.
- The guard is released after a normal successful close (doesn't leak and permanently
  block a symbol).
- The guard is released after a failed order too (same leak risk, different exit path).

The existing test harness's `_make_trader()` builds `LiveTrader` via `__new__` (bypassing
`__init__`) and manually sets attributes — had to add `trader._closing = set()` there too;
production's only construction path (`LiveTrader(...)` in `start_live_session`) already
goes through `__init__` and was unaffected.

## What I did not do

Did not touch any cost/EV gate. Did not open a status-pass or backlog-count PR — nothing
new to add there since #187's triage two days ago (no new fix-shaped PRs have landed in
between; still 43 open, unmerged). Did not attempt to merge any open PR.

## Verification

- Reproduced the race on pre-fix code: `create_order.call_count == 2`, second call raises
  `KeyError('BTC/USD')`.
- Confirmed fixed: `create_order.call_count == 1`, no exception, exactly one `None` /
  one `Trade` returned, position cleanly removed.
- `python -m pytest tests/test_live_trading.py -q` → 112 passed (was 109 before the 3 new tests).
- `python -m pytest tests/ -q` → **3656 passed, 0 failed** (master baseline is 3653 passed,
  0 failed per #186/#188 — net +3 new tests, no regressions, no new failures).
- This session's container was missing `pandas_ta`, `fastapi`, `pytest-asyncio` by default
  (same sandbox gap #188 flagged on 2026-12-05, which still has no approved setup script);
  worked around locally with `pip install -r requirements.txt && pip install pandas-ta`,
  not committed.
