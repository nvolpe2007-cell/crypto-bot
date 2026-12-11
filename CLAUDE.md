# Crypto Bot — Claude Context

## Multi-agent coordination (READ FIRST)
More than one autonomous agent works this repo (an interactive Claude Code session on the
owner's computer, plus scheduled cloud routines such as "dispatch"). **They do not share
memory** — coordination state lives in-repo, in [`WORKLOG.md`](WORKLOG.md) and here, never in
any agent's private memory. Rules:
1. **Never push to `master` directly. Work on a branch, open a PR, let the owner merge.** This
   is the gate that prevents one agent clobbering another's work (it has already happened once).
2. **`git fetch` before starting**, and read `WORKLOG.md` — master may have moved.
3. **Stay in your lane** (lane map in `WORKLOG.md`): directional-strategy files vs.
   brain/risk/observability files. Cross-lane edits → note it in `WORKLOG.md` first.
4. After pushing, confirm `python -m pytest tests/ -q` still collects. The "2 known
   pre-existing fails" note that used to live here is stale — repeated runs since at least
   2026-06-18 (see `WORKLOG.md`) have found the suite fully green (3653/3653 as of
   2026-12-11); a *new* run with a bare `pip install -r requirements.txt` session may instead
   hit **collection errors** from missing `fastapi`/`pytest-asyncio`/`scikit-learn` (sandbox
   dependency gap, not a code bug — install `requirements.txt` first). Distrust "dead code"
   verdicts on files with fresh tests — they may be another agent's in-flight work. See memory
   `multi_agent_master_races`.
5. **Log your work as a NEW FILE in [`worklog/`](worklog/README.md)** —
   `worklog/YYYY-MM-DD-<agent>-<slug>.md`. Never append to `WORKLOG.md`'s archive table.
   That table was a single append-only file, so any two concurrent PRs conflicted on it by
   construction (2026-07-28: 21 of 25 open PRs `CONFLICTING`, this file the common factor).
   One file per entry means two agents never collide. Read with
   `python scripts/worklog_index.py`.

## Project Location
`D:\crypto-bot\` (authoritative). Deployed to a Hetzner VPS at `178.105.41.226`.

## What This Is
A multi-strategy crypto bot in **paper trading mode** (no real money). It is **not**
the simple "EMA+RSI scalper" older notes describe — it's an accretion of several
strategies sharing one execution loop. Honest status: the directional side has no
proven edge and is usually idle; the funding-arb arms are the only thing that trades
in calm markets. See memory `bot-idle-dead-vol` and `strategy_cost_expectancy_fix`.

## How it actually runs (verified — see memory `deployment_topology`)
- VPS systemd service `crypto-bot` → `python run_all_bots.py` (from `/opt/crypto-bot`).
- `run_all_bots.py` → `ScalpingBot.start()` (`src/bot.py`) → **`run_paper_trading_session()` in `src/paper_trading.py`** ← this is where the real loop lives.
- DEX/stablecoin arb are wired but **disabled** (Binance/Bybit geo-blocked for US).
- Several repo files describing other entry points are stale; trust the above.

## Strategies in the loop (all run at once)
1. **Microstructure directional scalper** (`microstructure_strategy.py`) — OFI v2 +
   CVD + lead-lag + structure confluence. Currently **dormant**: its gate needs
   tick-level websocket data but gets 2s REST snapshots, so it ~never fires.
2. **Mean-reversion + OFI/lead-lag fast-track** — fallback signal paths in
   `paper_trading.py` when the microstructure gate returns HOLD.
3. **Funding-rate arbitrage** (`arbitrage/funding_arb_paper.py`) — two market-neutral
   paper arms (see memory `funding-arb-live`):
   - **"Funding Arb"** — aggressive: all symbols, both sides, taker cost (optimistic).
   - **"Funding Arb (majors)"** — conservative/honest: liquid majors, positive funding
     only, maker cost. Rarely trades; its P&L is believable.

## Decision pipeline (entry)
signal → **entry checklist** (`entry_checklist.py`: `atr_alive` min-volatility, cooldown,
kill filters, circuit breaker, sentiment, MTF) → **ProbabilityGate** (`probability_gate.py`:
stacks ~10 edges, quarter-Kelly sizing, conviction tiers, isotonic calibration) → execute.
`[FUNNEL]` heartbeat log shows where signals die.

## Core principle (do NOT violate)
Costs (~0.3% round-trip) dominate at this size. Filters like `atr_alive` correctly
**refuse negative-EV trades** — that's why the bot sits idle in flat markets. **Do not
loosen gates to force more trades**; that recreates the old ~1% win rate.

## External evidence (SSRN scan 2026-09-10)
The published literature was checked against this repo's own conclusions. Full note with
citations: vault `Notes/SSRN Literature Scan 2026-09-10.md`. Four things change how you work:

1. **Turnover screen — apply it BEFORE writing a backtest.** Novy-Marx & Velikov
   (SSRN 2535173) price a large anomaly set net of costs: most anomalies with **one-sided
   monthly turnover below ~50%** keep a significant net spread, **few above it do**. Any new
   directional candidate above that threshold is presumed dead until proven otherwise. This
   retrospectively explains the corpus — the microstructure scalper died at 73.6% fee drag
   because its turnover was never going to clear the bar; the multi-day trend and 4h swing
   arms are the survivors.
2. **Buy/hold spread is the best simple cost mitigation** (SSRN 3253359) — enter on a strict
   signal, exit on a looser one, so positions aren't churned at the boundary. This is
   structurally what `FUNDING_ARB_EXIT_CONFIRM_HOURS` does for the funding arms. **Correction
   (2026-12-11): this claim was stale.** The directional side's main signal-exit path in
   `paper_trading.py` already does the same thing — `SIGNAL_EXIT_STREAK` (added 2026-06-15,
   so it predates this scan) requires 2 consecutive opposing-signal bars before closing a
   signal-driven LONG/SHORT, while entry fires immediately once the checklist + probability
   gate pass on a single bar (regime-flip fast-exits, e.g. SHORT on TRENDING_UP, are
   deliberately exempt — those are risk exits, not signal churn). It's implemented as a
   bar-count debounce rather than an asymmetric magnitude threshold, so it's a narrower
   mechanism than a true buy/hold spread, but it already serves the same purpose on the
   directional side. What's still actually open: ATR-based SL/TP exits and other
   risk-management exits fire on a single bar with no debounce (correctly, since those must
   not be sticky) — don't conflate "add a buy/hold spread" with "debounce risk exits."
3. **The proof bar is in the right family, slightly low.** Harvey, Liu & Zhu (SSRN 2249314):
   with hundreds of mined factors, t>2.0 is meaningless and the honest floor is **t > 3.0**.
   At k=7 the Šidák family bar here sits near 2.68. Don't loosen it; know it's not generous.
4. **Confirmed independently:** time-series momentum strong / cross-sectional momentum weak
   in crypto under realistic assumptions (SSRN 4675565); trend factors survive costs only on
   **large liquid coins** (4601972); crypto overreactions are real and **not** exploitable
   after costs (3113177). These match `xsec_momentum_verdict`, the majors-only swing
   universe, and `meanrev_dead` respectively. Do not re-litigate them.

5. **NEVER compute a signal from aggregated multi-venue volume.** Cong, Li, Tang & Yang
   (SSRN 3530220): unregulated exchanges wash-trade **over 70%** of reported volume (Bitwise
   says up to 95%), detectable via Benford first-digit anomalies and trade-size rounding.
   Kraken-only *execution* protects fills; it does **not** protect a signal built from
   Binance/Bybit/aggregator volume. This is methodology lesson 3 (`altcoin-pairs` retraction)
   in another costume — robustness checks cannot detect a flaw uniformly present in the input.
   **The audit was run 2026-09-10 — don't repeat it, read the result.** Live paths are CLEAN:
   `paper_trading.py`'s whale-print filter reads `ccxt.kraken` OHLCV, every forward-test runner
   pulls `api.kraken.com`, and `funding_scanner.py` reads Binance/Bybit **funding rates only**
   (no turnover filter anywhere). One real exposure, **dormant**: `src/altperp/` feeds Bybit
   klines into `is_volume_spike(3× over 20 bars)`, which is a REQUIRED conjunct of the Tier-1
   flush-long gate — and since wash volume RISES under volatile conditions (SSRN 4971590), the
   contamination is *correlated with the gate firing*, biasing toward false positives in exactly
   the regime it exists to detect. `altperp.enabled: false`, so it's a latent trap for whoever
   re-enables it. `research_universe.py` separately ranks top-N by Bybit `turnover24h`. Both
   sites now carry warnings naming the fix (PR #125).
6. **Discount every published effect size by roughly half before forward-testing.** McLean &
   Pontiff (SSRN 2156623): published predictors return **26% less OOS and 58% less
   post-publication**. Every crypto trend paper that corroborates our surviving arm is
   published. Changes no verdict — changes the number you'd plan around. A published effect
   size is a ceiling, never a forecast.
7. **The crypto factor space is small.** Liu, Tsyvinski & Wu (SSRN 3379131): ten crypto
   long-short characteristics are **all absorbed by three factors — market, size, momentum**.
   There is no long tail of undiscovered edges to hunt. Also relevant to the shelved ML work:
   Gu, Kelly & Xiu (3159577) find ML's dominant signals are momentum, liquidity and volatility
   — it fit the known factors better, it did not find a fourth one.

**Two traps the literature will happily sell you.** *Calendar/seasonality*: SSRN papers claim
exploitable crypto day-of-week and time-of-day profits, several from a commercial backtest
shop; `exhaustive_search_320_zero` already ran calendar effects through MC + multiple-testing
+ OOS with **zero survivors** — trust the gauntlet. *Cross-venue arb*: BTC spreads of 8.67–15.69%
across 80 exchanges are real (SSRN 4816710) but concentrated on non-US, non-trustworthy and DEX
venues, and driven by capital controls across countries (3171204) — not reachable from a US
Kraken account, exactly as `altcoin-cross-venue-arb` concluded.

**One open tension, NOT a verdict:** Kim, Tse & Wald (SSRN 2786955) argue published TSMOM
results are largely driven by **volatility scaling rather than momentum itself**, while this
repo's `trend-signal-honest` walk-forward *rejected* inverse-vol sizing on the SMA(100) rule
(Sharpe 0.98 → 0.76) — contradicting the general vol-targeting endorsement further down this
file. It is a three-sided debate: Moreira & Muir (2659431) are FOR, Kim/Tse/Wald are for but
reframe the edge, Cederburg et al (3357038) are AGAINST on real-time performance, and our own
walk-forward is against. **The variable that actually differs:** Moreira/Muir scale a
*diversified factor portfolio*; we scaled a *single-asset binary trend rule*. Pre-register the
narrow version — does vol scaling help a BASKET, where diversification was already the only
thing that measured better? Don't assume either way.

## Key Files
```
src/bot.py                  # ScalpingBot entry; starts the paper session
src/paper_trading.py        # THE live loop: signals, gates, execution, funding arms, funnel
src/microstructure_strategy.py  # OFI/CVD/lead-lag confluence (dormant on REST)
src/probability_gate.py     # edge-stacking + Kelly/tier sizing + calibration
src/entry_checklist.py      # hard/soft entry gates (atr_alive, spread, vpin, session live here)
src/session_filter.py       # time-of-day edge: rates Asia/EU/US from the bot's own realised record
src/regime_detector.py      # trending/ranging/volatile/crash classification
src/order_flow.py / ofi_v2.py   # OFI v1 (book imbalance) / v2 (delta) — v1 feeds fast-track
arbitrage/funding_scanner.py    # real Binance/Bybit funding → state.json
arbitrage/funding_arb_paper.py  # cost-aware delta-neutral paper sim (2 arms)
config.yaml                 # pairs, risk, strategy params
run_all_bots.py             # process entry point (what the VPS runs)
```

## How to Run / Deploy
```powershell
python run_all_bots.py                          # run locally (what the VPS runs)
python -m pytest tests/ -q                      # tests
D:\crypto-bot\deploy\auto_deploy.ps1 -Commit -Message "..."   # commit→push→VPS pull→restart
ssh crypto-bot-vps "journalctl -u crypto-bot -f"             # watch live
```

## Funding-arb env knobs (no code change)
`FUNDING_ARB_MAX_APY` (cap, 150), `FUNDING_ARB_MIN_SIZE`/`MAX_SIZE`/`MAX_TOTAL`,
`FUNDING_ARB_COST_FRAC`, `FUNDING_ARB_ROLLUP_HOURS`, `FUNDING_ARB_NOTIFY_PER_TRADE`,
`FUNDING_ARB_ENABLED` (master switch for all arms),
`FUNDING_ARB_AGGRESSIVE_ENABLED` (default **0** — the Binance/Bybit "aggressive"
arm is FANTASY/not capturable for a US account and is QUARANTINED by default; set
1 to restore it as a research baseline),
`FUNDING_ARB_EXIT_CONFIRM_HOURS` (default **2.0** — a soft exit, funding_flipped or
apy_decayed, must hold continuously this long before closing, so one noisy snapshot
can't churn a position into a costly round-trip; 0 = fire on first snapshot; also a
per-arm constructor arg `exit_confirm_hours`). **Spot-borrow carry (short-spot legs, i.e. negative-funding
SHORT_SPOT_LONG_PERP trades — only the aggressive arm takes these):**
`FUNDING_ARB_BORROW_APY_MAJOR` (default 10), `FUNDING_ARB_BORROW_APY_ALT` (default 50);
set both 0 to restore the old borrow-free optimistic baseline. Without this the sim
charged only a flat entry cost and no carry, inflating the aggressive arm's microcap
shorts. **Kraken arm (aggressive maker-only config):**
`FUNDING_ARB_KRAKEN_COST_FRAC` (default 0.0054, maker-only),
`FUNDING_ARB_KRAKEN_MAX_BREAKEVEN_CYCLES` (cost-payback gate, default **4** —
tightened from 6 on 2026-06-19 for selectivity),
`FUNDING_ARB_KRAKEN_MAX_APY` (cap, default 300),
`FUNDING_ARB_KRAKEN_ALLOC` (all-in size per trade, default 100; arm is
`max_positions=1`), `FUNDING_ARB_KRAKEN_SYMBOLS` (base-symbol whitelist, default
= MAJOR_SYMBOLS; restricts the arm to liquid Kraken-majors so it stops chasing
microcaps), `FUNDING_ARB_KRAKEN_MIN_PERSISTENCE_CYCLES` (persistence
gate, default 2; 0 disables), `FUNDING_ARB_KRAKEN_MAX_FLIPS` (serial-flipper
blacklist, default 6). **Deleveraging-regime veto (2026-06-19):**
`FUNDING_ARB_REGIME_VETO_FRAC` (per-arm `regime_veto_frac`; the Kraken arm sets it
via `FUNDING_ARB_KRAKEN_REGIME_VETO`, default **0.6**) pauses NEW entries for a tick
when the share of observed liquid majors with NEGATIVE funding ≥ this (the carry
complex inverting = the fear/deleveraging regime this arm bled in); exits continue.
Fail-open below `FUNDING_ARB_REGIME_VETO_MIN_MAJORS` (default 5) distinct majors.
The Kraken arm was **re-armed** 2026-06-19 (`FUNDING_ARB_KRAKEN_MAX_DRAWDOWN` 25→40)
as a MEASURED forward test, justified by this regime veto + tighter breakeven — the
honest −$28 stays on the books; proof_scorecard judges whether the protections work.
Funding-history tracker (`arbitrage/funding_history.py`, `data/funding_history.json`)
tuned via `FUNDING_HISTORY_RETENTION_DAYS`/`_SAMPLE_MIN`/`_MAX_GAP_HOURS`/`_SAVE_SEC`.
See memory `funding_arb_kraken_bleed`.

## Session-filter env knobs (no code change)
Time-of-day gate (`src/session_filter.py`): `SESSION_MIN_SAMPLES` (default 20 — below this a
session is NEUTRAL/fail-open), `SESSION_WINRATE_FLOOR` (default 0.40 — Wilson lower-bound
floor; a window is only UNFAVORABLE when it BOTH loses money on average AND its win-rate LB
sits below this). `SESSION_FILTER_HARD=1` flips the gate from soft (measure-first: tag-only
in `swing_paper.py`, down-score in `entry_checklist.py`) to a hard veto — do this only after
the proof scorecard's "by session verdict" attribution confirms FAVORABLE windows out-earn
UNFAVORABLE ones. The gate reads the realised record only (`data/trade_journal.csv` +
`data/swing_paper_state.json`) — it never fabricates an edge.

## Risk controls (kill switch + per-arm loss caps)
**Master kill switch** (`src/kill_switch.py`): halts ALL new entries (directional +
every funding arm) while exits keep running. Two triggers — env `BOT_KILL_SWITCH=1`
or the flag file `data/KILL_SWITCH` (live-toggleable: `ssh … "touch
/opt/crypto-bot/data/KILL_SWITCH"` to stop, `rm` to resume; no restart). Fails OPEN.
**Per-arm funding loss cap** (`FundingArbPaperSim.max_drawdown_usd`): an arm halts new
entries once its cumulative net ≤ -cap (alert once on engage + on resume). Defaults:
`FUNDING_ARB_KRAKEN_MAX_DRAWDOWN` **40** (was lowered 40→25 on 2026-06-13 to retire the
arm after a ~-$28 bleed; **re-armed back to 40 on 2026-06-19** now that the deleveraging
regime veto + tighter breakeven address the regime-driven bleed — a measured forward
test, the −$28 stays on the books), `FUNDING_ARB_MAJORS_MAX_DRAWDOWN` 25,
`FUNDING_ARB_MAX_DRAWDOWN` 0 (aggressive/fantasy baseline left uncapped); 0 disables.
**Global funding cap** `FUNDING_ARB_GLOBAL_MAX_DRAWDOWN` (default 0/off): when the 3
arms' combined net breaches it, the merge loop engages the master kill. The directional
arm also honors the kill (funnel `skip:killed`). See memory `attribution_ledger` /
`risk_controls`.

## Swing cadence env knobs (no code change)
`swing_paper.py` now CAPS new entries toward "a few good trades, day and night" — it never
forces a trade (flat sessions take 0). `SWING_MAX_TRADES_DAY` (default 3) per day-window
(EU+US, 8-23 UTC), `SWING_MAX_TRADES_NIGHT` (default 3) per night-window (Asia, 0-7 UTC),
`SWING_MAX_OPEN_POSITIONS` (default 7; 7×$62.50≈$440 of the $500 paper bankroll). When more
setups qualify on one bar-close than the budget allows, conviction ranking (`_conviction`:
20-bar ROC + distance above EMA50) keeps the strongest. The locked 4h-majors entry edge
(`src/swing_strategy.py`) is untouched. **Universe stays the proven 6 majors** — the
2026-06-08 sweep found broadening bled, so `deploy/swing_cron.txt` keeps
`SWING_SYMBOLS=BTC,ETH,SOL,LTC,BCH,XRP`; a wider set must forward-prove on a SEPARATE
ledger first (`SWING_STATE_FILE` override + the commented measure-first cron line). See
memory `swing-frequency-1h-band`.

## Proof bar (proof_scorecard.py)
Pre-registered bar unchanged (executable & n≥30 & expectancy>0 & correlation-adjusted t>2)
but now **selection-bias aware**: with k arms judged at once it also requires a Šidák
family-wise t-bar (`_family_t_bar(k)`), so "best of k strategies cleared t>2" no longer
counts as proof. An arm clearing the single bar but not the family bar reads `PROVEN
(single) — NOT family-wise robust`; only `PROVEN ✓` counts in the final verdict. k=1
reproduces the original bar exactly. The weekly Telegram report (`scripts/weekly_report.py`)
now surfaces both the per-arm verdicts (§7) and the session-edge table (§8).
**Deflated Sharpe Ratio (Bailey & López de Prado, 2026-06-20):** each arm also reports a DSR =
P(true Sharpe > `sr0`), where `sr0 = _expected_max_sharpe(...)` is the expected MAX per-trade
Sharpe across the k arms tried (False Strategy Theorem), and the DSR widens the Sharpe's error
band for skew/kurtosis. Bar `DSR>0.95`. The final VERDICT now requires an arm to clear **both**
the family-wise clustered-t bar AND the DSR bar to count as robustly proven — the pre-registered
n≥30 / expectancy>0 / t>2 bar is unchanged; DSR only tightens, never loosens.

## AI brain context (what it's fed — no code change)
The Claude-Opus discretionary brain (`src/trade_brain.py`, runner `brain_paper.py`) is
prompt/context-based — it "learns" from what we feed it each run, not gradient training. It is
fed only **curated repo truth + its own record**, scoped to six understanding-targets (cost,
this system's unproven epistemic state, regime+persistence, correlation/BTC-beta, self-
calibration, the graveyard). Surfaces: (1) a durable **curated knowledge base**
(`src/brain_knowledge.py`) injected as a 2nd cached system block (`BRAIN_KNOWLEDGE=1`); (2)
**measure-first desk blocks** (`src/desk_blocks.py`): `proof_status` (system-wide proof verdicts
→ epistemic humility), `session_edge`, `swing_attribution` — toggles `BRAIN_BLOCK_PROOF`/
`_SESSION`/`_SWING` (default 1), each fail-safe→absent; (3) an enriched **memory** loop
(`build_memory`: win-rate by coin & action + worst-trade post-mortems with the losing thesis).
All REFINE/RISK-CHECK only — never new triggers; the brain's risk controls (drawdown stop,
F&G short-veto, correlation cap) are untouched. **ML models NOT trained:** XGBoost/calibrator
only train on the shelved negative-EV directional journal (empty OFI/lead-lag features); training
them would teach the losing scalper's patterns. Revisit only after retargeting ML to a strategy
that actually trades + full-feature labeled data. See memory `trade_brain`.

## Maker-only microstructure (OFI+CVD+OBI on Kraken) — 90-day re-test (foundation)
Re-testing the microstructure scalper (FAILED before at t≈−8.82 with TAKER cost on 2s-REST +
candle-CVD) under a legitimately different hypothesis: **real Kraken tick data + maker-only
fills**. Foundation landed (core mechanisms, unit-tested; live-loop wiring is the next stage):
- **Honest maker fill model** (`src/maker_fill.py`): a resting post-only limit fills ONLY when
  the tape trades THROUGH it (taker sell ≤ our bid / taker buy ≥ our ask), else cancels on
  timeout = **no trade**; adverse selection emerges naturally; maker fee, no spread-cross.
  Knobs `MAKER_FEE_SPOT` (0.0025), `MAKER_FILL_TIMEOUT_SECS` (30).
- **Tick CVD** (`src/cvd_tracker.TickCVDTracker`): real signed-volume CVD from `KrakenTradeFeed`
  (currently only → VPIN), replacing the candle Kaufman proxy; emits the same `CVDState`.
- **OBI** (`src/orderflow_ws.obi_from_book`): pure top-of-book imbalance helper for the gate.
- **Proof arm** `proof_scorecard._microstructure_forward()` (reads `data/micro_paper_state.json`,
  entry-minute clustered, executable=maker-only-longs-on-spot). **Do NOT expand to other
  exchanges until this arm reads PROVEN ✓ over ≥90 days.** (The Bybit parallel client is that
  post-proof "expand" step.) NEXT STAGE (needs on-VPS WS testing): fan `KrakenTradeFeed` out to
  CVD, wire OBI from `KrakenBookFeed`, route the live micro path through the maker model, record
  to the separate `data/micro_paper_state.json`.

## Volatility-target sizing (no code change)
`src/vol_sizing.py` adds realized-vol (inverse-vol) position sizing — the strongest-proven
sizing edge (vol targeting; ~Sharpe 0.99→1.54 in research). Multiplier =
clamp(`VOL_TARGET_ATR_PCT`/realized_atr_pct, `VOL_SIZE_FLOOR`, `VOL_SIZE_CAP`) (defaults
0.004 / 0.5 / 1.5), applied on the DIRECTIONAL main-loop sizing beside the IV monitor
(`CryptoVolMonitor` covers only BTC/ETH → alts previously sized flat; this covers all
symbols from the ATR already computed). `VOL_TARGET_SIZING=0` disables. Deliberately NOT
applied to the swing/funding/brain forward-tests — their pre-registered proofs assume
uniform sizing, so changing it mid-flight would corrupt an in-progress 90-day proof.

## Regime persistence (whipsaw filter — opt-in, no code change)
`src/regime_detector.PersistentRegime` wraps the raw `RegimeResult` stream: a NEW regime must
hold for `REGIME_PERSIST_BARS` consecutive bars before the stable label flips (the Statistical
Jump Model result — penalising switches is what makes regime detection beat buy-and-hold net of
costs). **CRASH is exempt** (risk-off engages immediately). Per-symbol state; held label carries
the current bar's metrics. **Default `REGIME_PERSIST_BARS=0` → passthrough** (zero behaviour
change), so it can't alter any in-flight proof until deliberately enabled; wired at the 3 regime
sites in `paper_trading.py` via `regime_persist.update(sym, regime_detector.detect(...))`.

## Telegram
Buy/sell/error + funding-arb alerts → chat ID `7553694317`. **Global mute:**
`CRYPTO_TELEGRAM_MUTE=1` silences EVERY crypto alert at the single `send_message`
chokepoint while the bot keeps trading normally (set it in the VPS `.env` + restart).
The `stockbot/` project posts via its OWN independent notifier (`STOCKBOT_TELEGRAM=1`,
`stockbot/notify.py`), so muting crypto does not affect stock posts and vice-versa.

## Status
- Paper mode. Scalper idle in low volatility (by design). Funding arms active.
- `archive/` holds removed one-off scripts (kept for reference, not on any path).
```
