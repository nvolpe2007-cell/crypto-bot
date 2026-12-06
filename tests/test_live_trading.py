"""
Unit tests for src/live_trading.py — LiveTrader order execution & accounting.

What is tested (all without real network calls or real money):
  - get_balance()        : happy path + exception → 0.0
  - reconcile_positions(): adds untracked exchange pos, removes ghost pos,
                           raises (does not swallow) on fetch failure
  - run_live_trading_session(): aborts startup without trading when
                           reconciliation fails, instead of proceeding blind
  - open_long()          : successful fill, insufficient balance, order failure,
                           unconfirmed fill status, correct SL/TP math
  - close_long()         : no position early-return, order failure, PnL sign
                           (profit & loss), position cleanup, trade appended
  - update_unrealized()  : positive / negative / multi-symbol
  - get_summary()        : equity, win/loss counts, pnl_pct, open_positions
  - _inject_live_price() : close updated, high raised, low lowered, copy returned
  - _quick_diagnose()    : OFI +/- issues/positives, STOP_LOSS, TAKE_PROFIT,
                           high/low confidence
"""

import sys
import types
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── Stub modules that live_trading.py imports but are heavy or irrelevant ───────
# These stubs are installed before the first import of src.live_trading so that
# live_trading.py's top-level `from .xxx import ...` statements resolve cleanly.

def _ensure_stub(name):
    """Install a MagicMock at sys.modules[name] only if not already present."""
    if name not in sys.modules:
        sys.modules[name] = MagicMock()


for _mod in [
    "src.regime_detector",
    "src.order_flow",
    "src.lead_lag_detector",
    "src.multi_timeframe",
    "src.ml_scorer",
    "src.learner",
    "src.market_sentiment",
    "src.kraken_ws",
    "src.notifications",
    "src.state",
    "src.portfolio_optimizer",
]:
    _ensure_stub(_mod)

# ── Now import the real module under test ────────────────────────────────────────
from src.live_trading import (
    LiveTrader,
    LivePosition,
    LiveAccount,
    _inject_live_price,
    _quick_diagnose,
    _update_chandelier_stop,
    _kill_switch_engaged,
    _daily_loss_halted,
    _sltp_circuit_alert,
    _sltp_circuit_cleared,
    _atr_alive,
    run_live_trading_session,
    FEE_RATE,
    ATR_TRAIL_MULT,
    _ATR_ALIVE_FLOOR,
)
from src.scientific_strategy import ScientificSignal
import src.kill_switch as kill_switch
from src.indicators import Signal
from src.exchange import ExchangeConnection, CircuitBreakerOpen
from src.backtester import Trade

import pandas as pd
import numpy as np


# ── Helpers ──────────────────────────────────────────────────────────────────────

def _make_signal(
    direction: str = "BUY",
    confidence: float = 80.0,
    atr: float = 500.0,
    close: float = 50_000.0,
    ofi: float = 0.20,
    rsi: float = 55.0,
    adx: float = 30.0,
) -> ScientificSignal:
    """Construct a minimal ScientificSignal for testing."""
    sig = Signal.BUY if direction == "BUY" else Signal.SELL
    return ScientificSignal(
        signal=sig,
        confidence=confidence,
        size_mult=1.0,
        ofi_score=20.0,
        lead_lag_score=15.0,
        regime_score=20.0,
        rsi_score=15.0,
        technical_score=10.0,
        funding_score=0.0,
        ofi=ofi,
        lead_lag_dir="BUY" if direction == "BUY" else "SELL",
        regime="TRENDING_UP",
        rsi=rsi,
        adx=adx,
        atr=atr,
        close=close,
        ema_fast=close * 1.001,
        ema_slow=close * 0.999,
        volume_ratio=1.2,
        funding_rate=0.0001,
    )


def _make_exchange() -> MagicMock:
    """Return a mock ExchangeConnection with async methods."""
    ex = MagicMock(spec=ExchangeConnection)
    ex.get_balance = AsyncMock(return_value={"USD": {"free": 1000.0}})
    ex.get_positions = AsyncMock(return_value=[])
    ex.create_order = AsyncMock(return_value={
        "id": "order-001",
        "status": "closed",
        "average": 50_000.0,
        "price": 50_000.0,
        "fee": {"cost": 1.30},
    })
    ex.fetch_order = AsyncMock(return_value={
        "id": "order-001",
        "status": "closed",
        "average": 50_000.0,
        "fee": {"cost": 1.30},
    })
    return ex


def _make_trader(initial_capital: float = 1000.0) -> LiveTrader:
    """Build a LiveTrader with mocked subsystems."""
    ex = _make_exchange()

    trader = LiveTrader.__new__(LiveTrader)
    trader.exchange = ex
    trader.symbols = ["BTC/USD", "ETH/USD", "SOL/USD"]
    trader.notifier = None
    trader.sentiment_monitor = None
    trader.public_ws = None
    trader.private_ws = None
    trader.running = False

    trader.strategy = MagicMock()
    trader.regime_detector = MagicMock()
    trader.ofi_calc = MagicMock()
    trader.lead_lag = MagicMock()
    trader.htf_filter = MagicMock()
    trader.journal = MagicMock()
    trader.learner = MagicMock()
    trader.ml_scorer = MagicMock()
    trader.ml_scorer.should_retrain.return_value = False

    trader.account = LiveAccount(initial_capital=initial_capital)
    trader.positions = {}
    trader._started_at = datetime.now(timezone.utc).isoformat()
    trader._closing = set()
    return trader


def _open_position(
    symbol: str = "BTC/USD",
    entry_price: float = 50_000.0,
    size: float = 0.001,
    size_usd: float = 50.0,
    sl: float = 49_000.0,
    tp: float = 52_000.0,
    signal: Optional[ScientificSignal] = None,
) -> LivePosition:
    return LivePosition(
        symbol=symbol,
        entry_time=datetime.now(timezone.utc),
        entry_price=entry_price,
        size=size,
        size_usd=size_usd,
        order_id="order-001",
        stop_loss_price=sl,
        take_profit_price=tp,
        entry_signal=signal,
    )


# ── get_balance ───────────────────────────────────────────────────────────────────

class TestGetBalance:
    def test_returns_free_usd(self):
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(
            return_value={"USD": {"free": 427.50}}
        )
        result = asyncio.run(trader.get_balance())
        assert result == pytest.approx(427.50)

    def test_returns_zero_on_exception(self):
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(side_effect=RuntimeError("timeout"))
        result = asyncio.run(trader.get_balance())
        assert result == 0.0

    def test_returns_zero_when_usd_missing(self):
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"BTC": {"free": 1.0}})
        result = asyncio.run(trader.get_balance())
        assert result == 0.0


# ── reconcile_positions ───────────────────────────────────────────────────────────

class TestReconcilePositions:
    def test_adds_untracked_exchange_position(self):
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(return_value=[
            {"symbol": "BTC/USD", "contracts": 0.001, "entryPrice": 50_000.0}
        ])
        asyncio.run(trader.reconcile_positions())
        assert "BTC/USD" in trader.positions
        pos = trader.positions["BTC/USD"]
        assert pos.entry_price == 50_000.0
        assert pos.order_id == "reconciled"

    def test_removes_ghost_position(self):
        """Bot thinks it has a position but exchange has none."""
        trader = _make_trader()
        trader.positions["ETH/USD"] = _open_position("ETH/USD")
        trader.exchange.get_positions = AsyncMock(return_value=[])
        asyncio.run(trader.reconcile_positions())
        assert "ETH/USD" not in trader.positions

    def test_fetch_failure_propagates_instead_of_assuming_empty(self):
        """A reconciliation failure must NOT be swallowed into "no open
        positions" — that could let the bot open a duplicate position on top
        of one already live on Kraken. The caller (run_live_trading_session)
        is responsible for aborting startup when this raises."""
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(
            side_effect=RuntimeError("network error")
        )
        with pytest.raises(RuntimeError):
            asyncio.run(trader.reconcile_positions())

    def test_ignores_zero_size_positions(self):
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(return_value=[
            {"symbol": "BTC/USD", "contracts": 0, "entryPrice": 50_000.0}
        ])
        asyncio.run(trader.reconcile_positions())
        assert "BTC/USD" not in trader.positions

    def test_falls_back_to_ticker_when_entry_and_mark_price_missing(self):
        """entryPrice/markPrice can be absent on some position responses —
        the position must still be tracked, not silently dropped."""
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(return_value=[
            {"symbol": "BTC/USD", "contracts": 0.001}
        ])
        trader.exchange.get_ticker = AsyncMock(return_value={"last": 51_000.0})
        asyncio.run(trader.reconcile_positions())
        assert "BTC/USD" in trader.positions
        assert trader.positions["BTC/USD"].entry_price == 51_000.0

    def test_raises_when_price_and_ticker_fallback_both_unavailable(self):
        """If we truly cannot determine a price for an untracked exchange
        position, silently dropping it would leave it untracked while still
        open on Kraken — the next signal loop would then open a SECOND
        position on top of it. Must raise and abort startup instead."""
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(return_value=[
            {"symbol": "BTC/USD", "contracts": 0.001}
        ])
        trader.exchange.get_ticker = AsyncMock(side_effect=RuntimeError("no ticker"))
        with pytest.raises(RuntimeError):
            asyncio.run(trader.reconcile_positions())
        assert "BTC/USD" not in trader.positions

    def test_ignores_unknown_symbol(self):
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(return_value=[
            {"symbol": "DOGE/USD", "contracts": 1000.0, "entryPrice": 0.15}
        ])
        asyncio.run(trader.reconcile_positions())
        assert "DOGE/USD" not in trader.positions

    def test_untracked_position_principal_included_in_equity(self):
        """get_balance() (free USD) is fetched BEFORE reconcile_positions() runs
        and never included capital already parked in a pre-existing position, so
        initial_capital must absorb that position's principal here — otherwise
        get_summary()'s total_equity (initial_capital + total_pnl + unrealized)
        silently drops it until the position closes and total_pnl catches up."""
        trader = _make_trader(initial_capital=1000.0)  # free USD only, e.g. after a restart
        trader.exchange.get_positions = AsyncMock(return_value=[
            {"symbol": "BTC/USD", "contracts": 0.002, "entryPrice": 50_000.0}
        ])
        asyncio.run(trader.reconcile_positions())

        assert trader.account.initial_capital == pytest.approx(1000.0 + 0.002 * 50_000.0)
        # No price move yet (unrealized_pnl defaults to 0.0) — equity must equal
        # free cash + the reconciled position's value, not free cash alone.
        s = trader.get_summary()
        assert s["total_equity"] == pytest.approx(1100.0)


# ── open_long ────────────────────────────────────────────────────────────────────

class TestOpenLong:
    def _run(self, coro):
        return asyncio.run(coro)

    def test_successful_fill_records_position(self):
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-123",
            "status": "closed",
            "average": 50_000.0,
            "fee": {"cost": 1.30},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))

        assert pos is not None
        assert "BTC/USD" in trader.positions
        assert trader.positions["BTC/USD"].order_id == "order-123"
        assert trader.positions["BTC/USD"].entry_price == 50_000.0

    def test_position_size_capped_at_95pct_balance(self):
        """size_usd larger than balance → capped at 95% of available funds."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 40.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-x", "status": "closed", "average": 1_000.0,
            "fee": {"cost": 0.10},
        })
        sig = _make_signal(close=1_000.0, atr=10.0)
        pos = self._run(trader.open_long("ETH/USD", 1_000.0, 200.0, sig))

        # 200 requested but only 40 * 0.95 = 38 available
        assert pos is not None
        assert pos.size_usd == pytest.approx(38.0)

    def test_insufficient_balance_returns_none(self):
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 3.0}})
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is None
        assert "BTC/USD" not in trader.positions

    def test_order_exception_returns_none(self):
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(side_effect=RuntimeError("rejected"))
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is None
        assert "BTC/USD" not in trader.positions

    def test_unconfirmed_status_returns_none(self):
        """An order that comes back with status 'open' must not be recorded."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-pending", "status": "open", "average": 50_000.0,
            "fee": {"cost": 0.0},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is None
        assert "BTC/USD" not in trader.positions

    def test_sl_tp_calculated_from_atr(self):
        """SL must be below entry price, TP above; ratio ≥ 2:1."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "o", "status": "closed", "average": 50_000.0,
            "fee": {"cost": 1.0},
        })
        sig = _make_signal(atr=500.0, close=50_000.0)
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))

        assert pos.stop_loss_price < pos.entry_price
        assert pos.take_profit_price > pos.entry_price
        sl_pct = (pos.entry_price - pos.stop_loss_price) / pos.entry_price
        tp_pct = (pos.take_profit_price - pos.entry_price) / pos.entry_price
        assert tp_pct / sl_pct >= 1.99

    def test_fee_accumulated_on_fill(self):
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "o", "status": "closed", "average": 50_000.0,
            "fee": {"cost": 2.60},
        })
        sig = _make_signal()
        self._run(trader.open_long("BTC/USD", 50_000.0, 100.0, sig))
        assert trader.account.total_fees == pytest.approx(2.60)

    def test_atr_and_high_water_mark_seeded_from_entry(self):
        """The chandelier trail needs atr_at_entry + a starting high-water mark —
        both must be populated at open, not left at the dataclass default."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "o", "status": "closed", "average": 50_000.0,
            "fee": {"cost": 1.0},
        })
        sig = _make_signal(atr=500.0, close=50_000.0)
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos.atr_at_entry == pytest.approx(500.0)
        assert pos.highest_price_since_entry == pytest.approx(50_000.0)

    def test_entry_fee_recorded_on_position(self):
        """The actual order fee must be stashed on the position so close_long()
        can use it later instead of re-deriving an estimate."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "o", "status": "closed", "average": 50_000.0,
            "fee": {"cost": 2.60},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 100.0, sig))
        assert pos.entry_fee == pytest.approx(2.60)


# ── open_long: empty-status fill verification ────────────────────────────────────
#
# Kraken market orders occasionally return status='' on the initial response
# before the fill is fully processed.  Previously, open_long() treated ''
# the same as 'closed'/'filled' and recorded the position without verification —
# a silent assumption that could record a position for an order that never
# actually filled.  Now, '' triggers a single fetch_order() poll: if that
# confirms fill, the position is recorded; otherwise it is rejected so the
# next startup reconcile_positions() can catch any real fill.

class TestOpenLongStatusVerification:
    def _run(self, coro):
        return asyncio.run(coro)

    def test_closed_status_does_not_call_fetch_order(self):
        """An explicit 'closed' status is unambiguous — no poll needed."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "o", "status": "closed", "average": 50_000.0,
            "fee": {"cost": 1.30},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is not None
        trader.exchange.fetch_order.assert_not_called()

    def test_empty_status_calls_fetch_order_for_verification(self):
        """status='' must trigger a fetch_order() poll rather than being
        accepted as a confirmed fill without verification."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-pending", "status": "", "average": 50_000.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(return_value={
            "id": "order-pending", "status": "closed",
            "average": 50_000.0, "fee": {"cost": 1.30},
        })
        sig = _make_signal()
        self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        trader.exchange.fetch_order.assert_called_once_with("order-pending", "BTC/USD")

    def test_empty_status_confirmed_by_poll_records_position(self):
        """When fetch_order() returns 'closed', the position must be recorded."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-pending", "status": "", "average": 0.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(return_value={
            "id": "order-pending", "status": "closed",
            "average": 50_100.0, "fee": {"cost": 1.30},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is not None
        assert "BTC/USD" in trader.positions

    def test_empty_status_confirmed_uses_polled_fill_price(self):
        """The position entry price must come from the polled order response,
        not the initial (pre-fill) response."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "o", "status": "", "average": 0.0, "fee": {"cost": 0.0},
        })
        polled_price = 50_200.0
        trader.exchange.fetch_order = AsyncMock(return_value={
            "id": "o", "status": "closed",
            "average": polled_price, "fee": {"cost": 1.30},
        })
        sig = _make_signal(close=polled_price)
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is not None
        assert pos.entry_price == pytest.approx(polled_price)

    def test_empty_status_still_empty_after_poll_returns_none(self):
        """If fetch_order() also returns '' the order is still unconfirmed —
        the position must NOT be recorded."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-pending", "status": "", "average": 50_000.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(return_value={
            "id": "order-pending", "status": "", "average": 50_000.0,
            "fee": {"cost": 0.0},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is None
        assert "BTC/USD" not in trader.positions

    def test_empty_status_fetch_order_exception_returns_none(self):
        """If fetch_order() raises, the position must not be recorded — we
        cannot confirm the fill and must not assume it happened."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-pending", "status": "", "average": 50_000.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(
            side_effect=RuntimeError("exchange timeout")
        )
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is None
        assert "BTC/USD" not in trader.positions

    def test_open_status_still_rejected_without_poll(self):
        """status='open' means the order is resting, not filled — must be
        rejected whether or not it was returned as empty initially."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "order-open", "status": "open", "average": 50_000.0,
            "fee": {"cost": 0.0},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is None
        assert "BTC/USD" not in trader.positions
        trader.exchange.fetch_order.assert_not_called()

    def test_no_order_id_skips_poll_and_rejects(self):
        """If the order response has no id, we cannot poll — treat as unconfirmed."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "", "status": "", "average": 50_000.0,
            "fee": {"cost": 0.0},
        })
        sig = _make_signal()
        pos = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert pos is None
        trader.exchange.fetch_order.assert_not_called()


# ── _update_chandelier_stop ─────────────────────────────────────────────────────

class TestUpdateChandelierStop:
    def _pos(self, entry=50_000.0, sl=49_000.0, atr=500.0, high=None):
        return LivePosition(
            symbol="BTC/USD", entry_time=datetime.now(timezone.utc),
            entry_price=entry, size=0.001, size_usd=50.0, order_id="o",
            stop_loss_price=sl, take_profit_price=entry * 1.03,
            atr_at_entry=atr, highest_price_since_entry=high if high is not None else entry,
        )

    def test_noop_when_atr_at_entry_unset(self):
        """Reconciled positions (atr_at_entry=0, the dataclass default) keep their
        static SL — the trail must not touch stop_loss_price or raise."""
        pos = self._pos(atr=0.0, sl=49_000.0)
        _update_chandelier_stop(pos, 60_000.0)
        assert pos.stop_loss_price == pytest.approx(49_000.0)

    def test_stop_unchanged_below_trail_distance(self):
        """Price hasn't moved enough above entry for the trail to exceed the
        original stop yet."""
        pos = self._pos(entry=50_000.0, sl=49_000.0, atr=500.0)
        _update_chandelier_stop(pos, 50_100.0)
        # trail = 50,100 - 2.5*500 = 48,850 < 49,000 original stop
        assert pos.stop_loss_price == pytest.approx(49_000.0)

    def test_stop_ratchets_up_on_new_high(self):
        pos = self._pos(entry=50_000.0, sl=49_000.0, atr=500.0)
        _update_chandelier_stop(pos, 52_000.0)
        # trail = 52,000 - 2.5*500 = 50,750 > 49,000 → ratchets up
        assert pos.stop_loss_price == pytest.approx(50_750.0)
        assert pos.highest_price_since_entry == pytest.approx(52_000.0)

    def test_stop_never_loosens_on_pullback(self):
        """A retrace after a new high must not pull the stop back down."""
        pos = self._pos(entry=50_000.0, sl=49_000.0, atr=500.0)
        _update_chandelier_stop(pos, 53_000.0)
        raised_stop = pos.stop_loss_price
        _update_chandelier_stop(pos, 51_500.0)   # pulls back, still above raised stop
        assert pos.stop_loss_price == pytest.approx(raised_stop)
        assert pos.highest_price_since_entry == pytest.approx(53_000.0)  # unchanged

    def test_high_water_mark_tracks_new_highs_only(self):
        pos = self._pos(entry=50_000.0, atr=500.0)
        _update_chandelier_stop(pos, 51_000.0)
        _update_chandelier_stop(pos, 50_500.0)   # lower — must not reset the mark
        assert pos.highest_price_since_entry == pytest.approx(51_000.0)

    def test_uses_module_atr_trail_mult_constant(self):
        pos = self._pos(entry=50_000.0, sl=0.0, atr=400.0)
        _update_chandelier_stop(pos, 55_000.0)
        assert pos.stop_loss_price == pytest.approx(55_000.0 - ATR_TRAIL_MULT * 400.0)


# ── _atr_alive ───────────────────────────────────────────────────────────────────
#
# paper_trading routes every entry through entry_checklist's `atr_alive` hard
# veto, refusing setups whose ATR can't clear the round-trip cost (CLAUDE.md's
# "Core principle" — costs dominate, and this gate is what keeps the bot from
# churning out negative-EV trades in dead volatility). Before this fix,
# live_trading's real-money entry path never ran any such check — it gated
# purely on confidence. These tests guard that the live loop now refuses the
# same dead-volatility setups paper already refuses, mirroring
# entry_checklist._atr_alive's threshold and fail-open behavior exactly.

class TestAtrAlive:
    def test_atr_above_floor_passes(self):
        sig = _make_signal(atr=500.0, close=50_000.0)  # ratio 1.0% >> floor
        assert _atr_alive(sig) is True

    def test_atr_below_floor_blocks(self):
        # floor default = max(0.0005, 0.5 * 0.003) = 0.0015 (0.15%)
        below = _ATR_ALIVE_FLOOR * 0.5
        sig = _make_signal(atr=50_000.0 * below, close=50_000.0)
        assert _atr_alive(sig) is False

    def test_atr_exactly_at_floor_passes(self):
        sig = _make_signal(atr=50_000.0 * _ATR_ALIVE_FLOOR, close=50_000.0)
        assert _atr_alive(sig) is True

    def test_missing_atr_fails_open(self):
        sig = _make_signal(atr=500.0, close=50_000.0)
        sig.atr = None
        assert _atr_alive(sig) is True

    def test_zero_atr_blocks(self):
        # A flat tape computes atr == 0.0 (not None) -- the most extreme
        # dead-vol case. Must be vetoed, matching entry_checklist (PR #162).
        sig = _make_signal(atr=0.0, close=50_000.0)
        assert _atr_alive(sig) is False

    def test_missing_close_fails_open(self):
        sig = _make_signal(atr=500.0, close=0.0)
        assert _atr_alive(sig) is True


# ── close_long ───────────────────────────────────────────────────────────────────

class TestCloseLong:
    def _run(self, coro):
        return asyncio.run(coro)

    def _setup_position(self, trader, symbol="BTC/USD",
                        entry_price=50_000.0, size=0.001, size_usd=50.0,
                        entry_fee=0.0):
        sig = _make_signal(close=entry_price)
        trader.positions[symbol] = LivePosition(
            symbol=symbol,
            entry_time=datetime.now(timezone.utc),
            entry_price=entry_price,
            size=size,
            size_usd=size_usd,
            order_id="entry-order",
            stop_loss_price=entry_price * 0.98,
            take_profit_price=entry_price * 1.03,
            entry_signal=sig,
            entry_fee=entry_fee,
        )

    def test_no_position_returns_none(self):
        trader = _make_trader()
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is None

    def test_profitable_close_positive_pnl(self):
        """Exit above entry price → positive PnL."""
        trader = _make_trader()
        self._setup_position(trader, entry_price=50_000.0, size=0.001, size_usd=50.0)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-order", "status": "closed",
            "average": 51_000.0, "fee": {"cost": 0.13},
        })
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is not None
        assert trade.pnl > 0

    def test_loss_close_negative_pnl(self):
        """Exit below entry price → negative PnL."""
        trader = _make_trader()
        self._setup_position(trader, entry_price=50_000.0, size=0.001, size_usd=50.0)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-order", "status": "closed",
            "average": 49_000.0, "fee": {"cost": 0.13},
        })
        trade = self._run(trader.close_long("BTC/USD", 49_000.0, "STOP_LOSS"))
        assert trade is not None
        assert trade.pnl < 0

    def test_position_removed_after_close(self):
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit", "status": "closed", "average": 51_000.0,
            "fee": {"cost": 0.13},
        })
        self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert "BTC/USD" not in trader.positions

    def test_trade_appended_to_closed_trades(self):
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit", "status": "closed", "average": 51_000.0,
            "fee": {"cost": 0.13},
        })
        self._run(trader.close_long("BTC/USD", 51_000.0, "TAKE_PROFIT"))
        assert len(trader.account.closed_trades) == 1

    def test_order_failure_returns_none_position_kept(self):
        """If the sell order throws, position stays open — don't wipe it."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(
            side_effect=RuntimeError("exchange down")
        )
        trade = self._run(trader.close_long("BTC/USD", 50_000.0, "SIGNAL"))
        assert trade is None
        assert "BTC/USD" in trader.positions

    def test_total_pnl_updated(self):
        trader = _make_trader()
        self._setup_position(trader, entry_price=50_000.0, size=0.002, size_usd=100.0)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit", "status": "closed", "average": 51_000.0,
            "fee": {"cost": 0.26},
        })
        self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trader.account.total_pnl != 0.0

    def test_pnl_uses_actual_entry_fee_not_flat_rate_reestimate(self):
        """Regression: PnL must subtract the real fee charged at entry (pos.entry_fee),
        not FEE_RATE * size_usd recomputed from scratch — those diverge whenever the
        actual fill fee differs from the flat-rate guess (maker fills, fee tiers...).
        Exit at the entry price isolates the fee math: price PnL is 0, so total PnL
        must equal exactly -(entry_fee + exit_fee).
        """
        trader = _make_trader()
        entry_fee = 5.0  # deliberately far from FEE_RATE * 100.0 == 0.26
        self._setup_position(trader, entry_price=50_000.0, size=0.002, size_usd=100.0,
                             entry_fee=entry_fee)
        exit_fee = 0.13
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit", "status": "closed", "average": 50_000.0,
            "fee": {"cost": exit_fee},
        })
        trade = self._run(trader.close_long("BTC/USD", 50_000.0, "SIGNAL"))
        assert trade.pnl == pytest.approx(-(entry_fee + exit_fee))
        assert trade.fees == pytest.approx(entry_fee + exit_fee)

    def test_pnl_pct_is_net_of_fees_not_gross_price_delta(self):
        """Regression: pnl_pct must be computed over (size_usd + entry_fee) cost basis,
        like pnl itself — not the raw (exit-entry)/entry price delta. With heavy fees a
        trade can show a positive price move yet still be a net loser; pnl_pct must
        agree with pnl's sign, not silently report a gross 'gain' on a losing trade.
        """
        trader = _make_trader()
        entry_fee = 5.0  # heavy fee relative to a $100 position
        self._setup_position(trader, entry_price=50_000.0, size=0.002, size_usd=100.0,
                             entry_fee=entry_fee)
        exit_fee = 0.26
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit", "status": "closed", "average": 51_000.0,  # +2% price move
            "fee": {"cost": exit_fee},
        })
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade.pnl < 0  # fees overwhelm the 2% gain
        cost_basis = 100.0 + entry_fee
        assert trade.pnl_pct == pytest.approx(trade.pnl / cost_basis * 100)
        assert trade.pnl_pct < 0  # must agree in sign with pnl, not report a gross +2%


class TestCloseLongConcurrencyGuard:
    """_sltp_watcher (price-based, every 1s) and the main tick loop (signal-based,
    every EVAL_INTERVAL) are separate asyncio tasks that can each decide the same
    real position should close in the same window. Both read self.positions before
    either's close_long() removes it (removal happens only after the order
    confirms), so without a guard both submit a real sell order for the same
    position — and the second call's `del self.positions[symbol]` then raises
    KeyError. Regression test for that race."""

    def _run(self, coro):
        return asyncio.run(coro)

    def _setup_position(self, trader, symbol="BTC/USD",
                        entry_price=50_000.0, size=0.001, size_usd=50.0):
        sig = _make_signal(close=entry_price)
        trader.positions[symbol] = LivePosition(
            symbol=symbol,
            entry_time=datetime.now(timezone.utc),
            entry_price=entry_price,
            size=size,
            size_usd=size_usd,
            order_id="entry-order",
            stop_loss_price=entry_price * 0.98,
            take_profit_price=entry_price * 1.03,
            entry_signal=sig,
        )

    def test_concurrent_close_calls_submit_only_one_order(self):
        trader = _make_trader()
        self._setup_position(trader)

        async def _delayed_create_order(*args, **kwargs):
            await asyncio.sleep(0.01)  # force both callers past the pos-is-not-None check first
            return {"id": "exit-order", "status": "closed",
                    "average": 51_000.0, "fee": {"cost": 0.13}}
        trader.exchange.create_order = AsyncMock(side_effect=_delayed_create_order)

        async def _both():
            return await asyncio.gather(
                trader.close_long("BTC/USD", 51_000.0, "SIGNAL"),
                trader.close_long("BTC/USD", 51_000.0, "STOP_LOSS"),
            )

        results = self._run(_both())
        assert trader.exchange.create_order.call_count == 1
        # Exactly one caller gets the real Trade; the other is a no-op (None),
        # not a KeyError from a second del self.positions[symbol].
        assert sorted(r is None for r in results) == [False, True]
        assert "BTC/USD" not in trader.positions

    def test_closing_guard_released_after_completion(self):
        """The guard must not leak — a later close_long() call for the same
        symbol (e.g. a different position opened after this one closed) must
        not be permanently blocked."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-order", "status": "closed",
            "average": 51_000.0, "fee": {"cost": 0.13},
        })
        self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert "BTC/USD" not in trader._closing

    def test_closing_guard_released_on_order_exception(self):
        """A failed order must release the guard too, or every future close
        attempt for that symbol becomes a permanent silent no-op."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(side_effect=RuntimeError("rejected"))
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is None
        assert "BTC/USD" not in trader._closing


class TestCloseLongStatusVerification:
    """close_long() must verify the sell actually filled before deleting the
    position, mirroring open_long()'s TestOpenLongStatusVerification — an
    unconfirmed sell must NOT be treated as a closed position, since
    _sltp_watcher() stops protecting anything no longer in trader.positions."""

    def _run(self, coro):
        return asyncio.run(coro)

    def _setup_position(self, trader, symbol="BTC/USD", entry_price=50_000.0,
                        size=0.001, size_usd=50.0, entry_fee=0.0):
        sig = _make_signal(close=entry_price)
        trader.positions[symbol] = LivePosition(
            symbol=symbol,
            entry_time=datetime.now(timezone.utc),
            entry_price=entry_price,
            size=size,
            size_usd=size_usd,
            order_id="entry-order",
            stop_loss_price=entry_price * 0.98,
            take_profit_price=entry_price * 1.03,
            entry_signal=sig,
            entry_fee=entry_fee,
        )

    def test_closed_status_does_not_call_fetch_order(self):
        """An explicit 'closed' status is unambiguous — no poll needed."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit", "status": "closed", "average": 51_000.0,
            "fee": {"cost": 0.13},
        })
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is not None
        trader.exchange.fetch_order.assert_not_called()

    def test_empty_status_calls_fetch_order_for_verification(self):
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "", "average": 51_000.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "closed",
            "average": 51_000.0, "fee": {"cost": 0.13},
        })
        self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        trader.exchange.fetch_order.assert_called_once_with("exit-pending", "BTC/USD")

    def test_empty_status_confirmed_by_poll_closes_position(self):
        """When fetch_order() confirms the fill, the position must still be
        closed out (trade recorded, position removed) — same as before this
        fix, just with the poll in between."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "", "average": 0.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "closed",
            "average": 51_000.0, "fee": {"cost": 0.13},
        })
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is not None
        assert trade.exit_price == pytest.approx(51_000.0)
        assert "BTC/USD" not in trader.positions
        assert len(trader.account.closed_trades) == 1

    def test_empty_status_still_empty_after_poll_keeps_position_open(self):
        """If the sell is still unconfirmed after polling, the position must
        stay in trader.positions (so sltp_watcher keeps protecting it) and no
        Trade/PnL may be recorded from a fill that may not have happened."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "", "average": 51_000.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "", "average": 51_000.0,
            "fee": {"cost": 0.0},
        })
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is None
        assert "BTC/USD" in trader.positions
        assert len(trader.account.closed_trades) == 0
        assert trader.account.total_pnl == 0.0

    def test_empty_status_fetch_order_exception_keeps_position_open(self):
        """If fetch_order() itself raises, treat the fill as unconfirmed —
        don't assume success and wipe the position."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "", "average": 51_000.0,
            "fee": {"cost": 0.0},
        })
        trader.exchange.fetch_order = AsyncMock(side_effect=RuntimeError("timeout"))
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is None
        assert "BTC/USD" in trader.positions

    def test_open_status_still_rejected_without_poll(self):
        """A non-empty but non-terminal status ('open') must not be treated
        as filled, and must not trigger a poll (only empty status does)."""
        trader = _make_trader()
        self._setup_position(trader)
        trader.exchange.create_order = AsyncMock(return_value={
            "id": "exit-pending", "status": "open", "average": 51_000.0,
            "fee": {"cost": 0.0},
        })
        trade = self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))
        assert trade is None
        assert "BTC/USD" in trader.positions
        trader.exchange.fetch_order.assert_not_called()


# ── update_unrealized ─────────────────────────────────────────────────────────────

class TestUpdateUnrealized:
    def test_positive_move_positive_unrealized(self):
        trader = _make_trader()
        trader.positions["BTC/USD"] = _open_position("BTC/USD", entry_price=50_000.0, size=0.001)
        trader.update_unrealized({"BTC/USD": 51_000.0})
        assert trader.positions["BTC/USD"].unrealized_pnl == pytest.approx(1.0)

    def test_negative_move_negative_unrealized(self):
        trader = _make_trader()
        trader.positions["BTC/USD"] = _open_position("BTC/USD", entry_price=50_000.0, size=0.001)
        trader.update_unrealized({"BTC/USD": 49_000.0})
        assert trader.positions["BTC/USD"].unrealized_pnl == pytest.approx(-1.0)

    def test_multi_symbol_update(self):
        trader = _make_trader()
        trader.positions["BTC/USD"] = _open_position("BTC/USD", entry_price=50_000.0, size=0.001)
        trader.positions["ETH/USD"] = _open_position("ETH/USD", entry_price=3_000.0, size=0.01)
        trader.update_unrealized({"BTC/USD": 51_000.0, "ETH/USD": 2_900.0})
        assert trader.positions["BTC/USD"].unrealized_pnl == pytest.approx(1.0)
        assert trader.positions["ETH/USD"].unrealized_pnl == pytest.approx(-1.0)

    def test_ignores_symbol_not_in_positions(self):
        trader = _make_trader()
        trader.update_unrealized({"BTC/USD": 51_000.0})  # no positions — must not raise


# ── get_summary ───────────────────────────────────────────────────────────────────

class TestGetSummary:
    def test_empty_state_returns_initial_capital_as_equity(self):
        trader = _make_trader(initial_capital=1000.0)
        s = trader.get_summary()
        assert s["total_equity"] == pytest.approx(1000.0)
        assert s["total_pnl"] == 0.0
        assert s["open_positions"] == 0
        assert s["closed_trades"] == 0

    def test_equity_includes_unrealized_pnl(self):
        trader = _make_trader(initial_capital=1000.0)
        pos = _open_position("BTC/USD")
        pos.unrealized_pnl = 25.0
        trader.positions["BTC/USD"] = pos
        s = trader.get_summary()
        assert s["total_equity"] == pytest.approx(1025.0)

    def test_win_loss_counts_correct(self):
        trader = _make_trader(initial_capital=1000.0)
        now = datetime.now(timezone.utc)
        trader.account.closed_trades = [
            Trade(entry_time=now, exit_time=now, entry_price=100.0, exit_price=110.0,
                  size=1.0, side="sell", pnl=10.0, pnl_pct=10.0, fees=0.1),
            Trade(entry_time=now, exit_time=now, entry_price=100.0, exit_price=90.0,
                  size=1.0, side="sell", pnl=-10.0, pnl_pct=-10.0, fees=0.1),
            Trade(entry_time=now, exit_time=now, entry_price=100.0, exit_price=115.0,
                  size=1.0, side="sell", pnl=15.0, pnl_pct=15.0, fees=0.1),
        ]
        s = trader.get_summary()
        assert s["winning_trades"] == 2
        assert s["losing_trades"] == 1
        assert s["closed_trades"] == 3

    def test_pnl_pct_calculation(self):
        trader = _make_trader(initial_capital=200.0)
        trader.account.total_pnl = 20.0
        s = trader.get_summary()
        assert s["pnl_pct"] == pytest.approx(10.0)


# ── _inject_live_price ────────────────────────────────────────────────────────────

class TestInjectLivePrice:
    def _make_df(self, close=50_000.0, high=51_000.0, low=49_000.0) -> pd.DataFrame:
        idx = pd.date_range("2024-01-01", periods=3, freq="1min")
        df = pd.DataFrame({
            "open":   [close] * 3,
            "high":   [high] * 3,
            "low":    [low] * 3,
            "close":  [close] * 3,
            "volume": [1.0] * 3,
        }, index=idx)
        return df

    def test_close_is_updated(self):
        df = self._make_df(close=50_000.0)
        result = _inject_live_price(df, 52_000.0)
        assert float(result["close"].iloc[-1]) == pytest.approx(52_000.0)

    def test_high_raised_when_price_exceeds_current_high(self):
        df = self._make_df(close=50_000.0, high=51_000.0)
        result = _inject_live_price(df, 55_000.0)
        assert float(result["high"].iloc[-1]) == pytest.approx(55_000.0)

    def test_high_unchanged_when_price_below_current_high(self):
        df = self._make_df(close=50_000.0, high=51_000.0)
        result = _inject_live_price(df, 50_500.0)
        assert float(result["high"].iloc[-1]) == pytest.approx(51_000.0)

    def test_low_lowered_when_price_falls_below_current_low(self):
        df = self._make_df(close=50_000.0, low=49_000.0)
        result = _inject_live_price(df, 48_000.0)
        assert float(result["low"].iloc[-1]) == pytest.approx(48_000.0)

    def test_low_unchanged_when_price_above_current_low(self):
        df = self._make_df(close=50_000.0, low=49_000.0)
        result = _inject_live_price(df, 49_500.0)
        assert float(result["low"].iloc[-1]) == pytest.approx(49_000.0)

    def test_returns_copy_not_mutates_original(self):
        df = self._make_df(close=50_000.0)
        original_close = float(df["close"].iloc[-1])
        _inject_live_price(df, 55_000.0)
        assert float(df["close"].iloc[-1]) == pytest.approx(original_close)

    def test_earlier_rows_unchanged(self):
        df = self._make_df(close=50_000.0)
        result = _inject_live_price(df, 99_000.0)
        assert float(result["close"].iloc[0]) == pytest.approx(50_000.0)
        assert float(result["close"].iloc[1]) == pytest.approx(50_000.0)


# ── _quick_diagnose ───────────────────────────────────────────────────────────────

class TestQuickDiagnose:
    def _sig(self, ofi=None, confidence=80.0):
        return _make_signal(ofi=ofi, confidence=confidence)

    def test_positive_ofi_confirms_direction(self):
        issues, positives = _quick_diagnose(10.0, "SIGNAL", self._sig(ofi=0.20))
        assert any("OFI" in p for p in positives)
        assert not any("OFI" in i for i in issues)

    def test_negative_ofi_warns_against_direction(self):
        issues, positives = _quick_diagnose(-5.0, "STOP_LOSS", self._sig(ofi=-0.20))
        assert any("OFI" in i for i in issues)

    def test_no_ofi_neither_issue_nor_positive(self):
        issues, positives = _quick_diagnose(5.0, "SIGNAL", self._sig(ofi=None))
        assert not any("OFI" in x for x in issues + positives)

    def test_stop_loss_reason_adds_issue(self):
        issues, _ = _quick_diagnose(-10.0, "STOP_LOSS", self._sig())
        assert any("stop" in i.lower() or "Stopped" in i for i in issues)

    def test_take_profit_reason_adds_positive(self):
        _, positives = _quick_diagnose(10.0, "TAKE_PROFIT", self._sig())
        assert any("Target" in p or "reached" in p for p in positives)

    def test_high_confidence_adds_positive(self):
        _, positives = _quick_diagnose(10.0, "SIGNAL", self._sig(confidence=95.0))
        assert any("confidence" in p.lower() or "conviction" in p.lower() for p in positives)

    def test_low_confidence_adds_issue(self):
        issues, _ = _quick_diagnose(5.0, "SIGNAL", self._sig(confidence=65.0))
        assert any("confidence" in i.lower() for i in issues)


# ── CircuitBreakerOpen handling ───────────────────────────────────────────────────

class TestCircuitBreakerOpenHandling:
    """
    Verify that CircuitBreakerOpen raised by the exchange propagates correctly
    rather than being silently swallowed as a generic "order failed" error.

    Paper trading handles this properly (paper_trading.py imports and catches
    CircuitBreakerOpen in 5 places).  These tests guard the equivalent paths
    in live_trading.py.
    """

    def _run(self, coro):
        return asyncio.run(coro)

    def test_open_long_propagates_circuit_breaker_open(self):
        """CircuitBreakerOpen from create_order must NOT be caught as a plain
        order failure — it must propagate so the main loop can sleep the correct
        cooldown, not just log 'Buy order FAILED'."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(
            side_effect=CircuitBreakerOpen("exchange down", remaining_seconds=30.0)
        )
        sig = _make_signal()
        with pytest.raises(CircuitBreakerOpen):
            self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))

    def test_open_long_propagated_circuit_breaker_carries_remaining_seconds(self):
        """The re-raised exception must retain remaining_seconds so the caller
        can sleep the right duration."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(
            side_effect=CircuitBreakerOpen("down", remaining_seconds=45.0)
        )
        sig = _make_signal()
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert exc_info.value.remaining_seconds == pytest.approx(45.0)

    def test_open_long_does_not_record_position_on_circuit_breaker(self):
        """No position must be recorded when the circuit trips — the order
        was never placed."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(
            side_effect=CircuitBreakerOpen("down", remaining_seconds=10.0)
        )
        sig = _make_signal()
        try:
            self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        except CircuitBreakerOpen:
            pass
        assert "BTC/USD" not in trader.positions

    def test_close_long_propagates_circuit_breaker_open(self):
        """CircuitBreakerOpen during a sell must propagate — position stays
        open and the caller decides how long to wait before retrying."""
        trader = _make_trader()
        trader.positions["BTC/USD"] = _open_position("BTC/USD")
        trader.exchange.create_order = AsyncMock(
            side_effect=CircuitBreakerOpen("exchange down", remaining_seconds=60.0)
        )
        with pytest.raises(CircuitBreakerOpen):
            self._run(trader.close_long("BTC/USD", 51_000.0, "SIGNAL"))

    def test_close_long_keeps_position_open_on_circuit_breaker(self):
        """If the sell order cannot be placed because the circuit is open,
        the position must NOT be removed — it is still live on the exchange."""
        trader = _make_trader()
        trader.positions["BTC/USD"] = _open_position("BTC/USD")
        trader.exchange.create_order = AsyncMock(
            side_effect=CircuitBreakerOpen("down", remaining_seconds=30.0)
        )
        try:
            self._run(trader.close_long("BTC/USD", 51_000.0, "TAKE_PROFIT"))
        except CircuitBreakerOpen:
            pass
        assert "BTC/USD" in trader.positions, "Position must remain open; sell was never executed"

    def test_regular_order_exception_still_returns_none(self):
        """Regression: plain order failures (network, rejection) must still
        return None — they must NOT be caught by the CircuitBreakerOpen handler."""
        trader = _make_trader()
        trader.exchange.get_balance = AsyncMock(return_value={"USD": {"free": 500.0}})
        trader.exchange.create_order = AsyncMock(side_effect=RuntimeError("rejected"))
        sig = _make_signal()
        result = self._run(trader.open_long("BTC/USD", 50_000.0, 50.0, sig))
        assert result is None  # swallowed as before — circuit breaker change is non-breaking


# ── run_live_trading_session: reconciliation-failure abort ────────────────────────

class TestRunLiveTradingSessionReconcileAbort:
    """A reconciliation failure at startup must abort before any trading
    begins, rather than proceeding with an unknown position state."""

    def test_aborts_without_trading_when_reconciliation_fails(self):
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(side_effect=RuntimeError("network error"))
        notifier = MagicMock()
        asyncio.run(run_live_trading_session(
            exchange=trader.exchange, trader=trader, symbols=trader.symbols,
            notifier=notifier,
        ))
        assert trader.running is False
        assert trader.positions == {}
        notifier.send_message.assert_called_once()
        assert "aborted" in notifier.send_message.call_args[0][0].lower()

    def test_does_not_raise_when_no_notifier_configured(self):
        """The abort path must not blow up just because no notifier is wired."""
        trader = _make_trader()
        trader.exchange.get_positions = AsyncMock(side_effect=RuntimeError("network error"))
        asyncio.run(run_live_trading_session(
            exchange=trader.exchange, trader=trader, symbols=trader.symbols,
            notifier=None,
        ))
        assert trader.running is False


# ── _kill_switch_engaged ────────────────────────────────────────────────────────
#
# The master kill switch (src/kill_switch.py) halts NEW entries across every
# paper arm via BOT_KILL_SWITCH=1 or the data/KILL_SWITCH flag file. Before this
# fix, run_live_trading_session never checked it — engaging the kill switch
# would not have stopped the live trader from opening new real positions. These
# tests guard that the live loop now honors the same flag.

@pytest.fixture
def kill_isolated(tmp_path, monkeypatch):
    """Isolate the flag file and clear the env trigger so tests don't collide
    with any real data/KILL_SWITCH or ambient env."""
    monkeypatch.setattr(kill_switch, "KILL_FILE", str(tmp_path / "KILL_SWITCH"))
    monkeypatch.delenv("BOT_KILL_SWITCH", raising=False)
    return kill_switch


class TestKillSwitchEngaged:
    def test_not_killed_returns_false(self, kill_isolated):
        assert _kill_switch_engaged(notifier=None, was_killed=False) is False

    def test_engaged_via_flag_file_returns_true(self, kill_isolated):
        kill_isolated.engage("test")
        assert _kill_switch_engaged(notifier=None, was_killed=False) is True

    def test_engaged_via_env_returns_true(self, kill_isolated, monkeypatch):
        monkeypatch.setenv("BOT_KILL_SWITCH", "1")
        assert _kill_switch_engaged(notifier=None, was_killed=False) is True

    def test_notifies_once_on_engage_transition(self, kill_isolated):
        notifier = MagicMock()
        kill_isolated.engage("test")
        # First check: transition False -> True, should notify
        killed = _kill_switch_engaged(notifier, was_killed=False)
        assert killed is True
        assert notifier.send_message.call_count == 1
        assert "engaged" in notifier.send_message.call_args[0][0].lower()

        # Second check: still killed, no new transition, no extra notification
        killed = _kill_switch_engaged(notifier, was_killed=killed)
        assert killed is True
        assert notifier.send_message.call_count == 1

    def test_notifies_once_on_release_transition(self, kill_isolated):
        notifier = MagicMock()
        # Transition True -> False should notify "released"
        killed = _kill_switch_engaged(notifier, was_killed=True)
        assert killed is False
        assert notifier.send_message.call_count == 1
        assert "released" in notifier.send_message.call_args[0][0].lower()

    def test_no_notifier_does_not_raise(self, kill_isolated):
        kill_isolated.engage("test")
        assert _kill_switch_engaged(notifier=None, was_killed=False) is True

    def test_notifier_exception_swallowed(self, kill_isolated):
        notifier = MagicMock()
        notifier.send_message.side_effect = RuntimeError("telegram down")
        kill_isolated.engage("test")
        # Must not raise even though send_message blows up
        assert _kill_switch_engaged(notifier, was_killed=False) is True


# ── _daily_loss_halted ───────────────────────────────────────────────────────────
#
# Before this fix, breaching the daily loss cap set trader.running=False, which
# also stops the background _sltp_watcher (and every other background task) —
# they all loop on `while trader.running:`. That abandoned any position still
# open at the moment of breach with zero further stop-loss/take-profit
# protection until a human intervened. This helper instead halts NEW entries
# only, mirroring _kill_switch_engaged's halt-not-kill pattern, and never
# touches trader.running.

class TestDailyLossHalted:
    def test_under_threshold_returns_false(self):
        assert _daily_loss_halted(None, session_loss=10.0, max_daily_loss=15.0, was_halted=False) is False

    def test_at_threshold_engages(self):
        assert _daily_loss_halted(None, session_loss=15.0, max_daily_loss=15.0, was_halted=False) is True

    def test_over_threshold_engages(self):
        assert _daily_loss_halted(None, session_loss=42.0, max_daily_loss=15.0, was_halted=False) is True

    def test_stays_latched_even_if_loss_recovers(self):
        """A later winning exit pulling session_loss back under the cap must
        not silently re-arm entries — that needs a manual restart."""
        assert _daily_loss_halted(None, session_loss=0.0, max_daily_loss=15.0, was_halted=True) is True

    def test_notifies_once_on_breach(self):
        notifier = MagicMock()
        halted = _daily_loss_halted(notifier, session_loss=20.0, max_daily_loss=15.0, was_halted=False)
        assert halted is True
        assert notifier.send_message.call_count == 1
        msg = notifier.send_message.call_args[0][0]
        assert "DAILY LOSS LIMIT" in msg
        assert "20.00" in msg

    def test_does_not_renotify_while_still_halted(self):
        notifier = MagicMock()
        halted = _daily_loss_halted(notifier, session_loss=20.0, max_daily_loss=15.0, was_halted=False)
        halted = _daily_loss_halted(notifier, session_loss=25.0, max_daily_loss=15.0, was_halted=halted)
        assert halted is True
        assert notifier.send_message.call_count == 1

    def test_no_notifier_does_not_raise(self):
        assert _daily_loss_halted(None, session_loss=20.0, max_daily_loss=15.0, was_halted=False) is True

    def test_notifier_exception_swallowed(self):
        notifier = MagicMock()
        notifier.send_message.side_effect = RuntimeError("telegram down")
        assert _daily_loss_halted(notifier, session_loss=20.0, max_daily_loss=15.0, was_halted=False) is True


# ── _sltp_circuit_alert / _sltp_circuit_cleared ─────────────────────────────────
#
# Before this fix, the SL/TP watcher's per-symbol try/except caught
# CircuitBreakerOpen with the same blanket `except Exception: logger.debug(...)`
# used for routine fetch failures — meaning a triggered stop-loss that could
# not execute (because the exchange order circuit tripped) failed completely
# silently, with no Telegram alert and no log above debug level, while a real
# position sat past its stop. These helpers alert once on the transition into
# / out of that blocked state, mirroring _kill_switch_engaged's pattern.

class TestSltpCircuitAlert:
    def test_returns_true_blocked_state(self):
        assert _sltp_circuit_alert(None, "BTC/USD", 30.0, was_blocked=False) is True

    def test_notifies_once_on_first_block(self):
        notifier = MagicMock()
        blocked = _sltp_circuit_alert(notifier, "BTC/USD", 30.0, was_blocked=False)
        assert blocked is True
        assert notifier.send_message.call_count == 1
        msg = notifier.send_message.call_args[0][0]
        assert "BTC/USD" in msg
        assert "circuit breaker" in msg.lower()

    def test_does_not_renotify_while_still_blocked(self):
        notifier = MagicMock()
        _sltp_circuit_alert(notifier, "BTC/USD", 30.0, was_blocked=False)
        _sltp_circuit_alert(notifier, "BTC/USD", 25.0, was_blocked=True)
        assert notifier.send_message.call_count == 1

    def test_no_notifier_does_not_raise(self):
        assert _sltp_circuit_alert(None, "ETH/USD", 10.0, was_blocked=False) is True

    def test_notifier_exception_swallowed(self):
        notifier = MagicMock()
        notifier.send_message.side_effect = RuntimeError("telegram down")
        assert _sltp_circuit_alert(notifier, "BTC/USD", 30.0, was_blocked=False) is True


class TestSltpCircuitCleared:
    def test_returns_false_blocked_state(self):
        assert _sltp_circuit_cleared(None, "BTC/USD") is False

    def test_notifies_on_clear(self):
        notifier = MagicMock()
        cleared = _sltp_circuit_cleared(notifier, "BTC/USD")
        assert cleared is False
        notifier.send_message.assert_called_once()
        msg = notifier.send_message.call_args[0][0]
        assert "BTC/USD" in msg

    def test_no_notifier_does_not_raise(self):
        assert _sltp_circuit_cleared(None, "ETH/USD") is False

    def test_notifier_exception_swallowed(self):
        notifier = MagicMock()
        notifier.send_message.side_effect = RuntimeError("telegram down")
        assert _sltp_circuit_cleared(notifier, "BTC/USD") is False
