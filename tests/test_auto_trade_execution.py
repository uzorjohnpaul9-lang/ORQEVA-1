import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.db.models import EXCHANGE_CONNECTIONS
from backend.services import auto_trade_service
from backend.services import risk_service
from backend.services import order_executor
from backend.db.schemas import AutoTradeSettings
from backend.services.auto_trade_service import (
    _claim,
    _log,
    _size_trade,
    normalize_symbols,
    symbol_allowed,
    update_settings,
)
from backend.services.order_executor import _already_closed


def _status(account_value=100000.0, total_exposure=0.0, max_pos=10.0,
            max_exposure=risk_service.MAX_TOTAL_EXPOSURE_PCT):
    return {
        "account_value": account_value,
        "total_exposure": total_exposure,
        "open_positions": 0,
        "max_positions": 10,
        "daily_loss_used_pct": 0.0,
        "daily_loss_limit": 5000.0,
        "trades_today": 0,
        "max_daily_trades": 20,
        "kill_switch_active": False,
        "limits": {
            "max_position_size_pct": max_pos,
            "max_total_exposure_pct": max_exposure,
            "max_daily_trades": 20,
        },
    }


class TestRiskTolerances(unittest.TestCase):
    def _check(self, qty, price, status):
        return asyncio.run(risk_service.pre_trade_check(None, "u1", "forex", qty, price, status=status))

    def test_exact_position_cap_is_allowed(self):
        allowed, reason = self._check(100.0, 100.0, _status())
        self.assertTrue(allowed, reason)

    def test_position_cap_over_by_a_hair_is_rejected(self):
        allowed, reason = self._check(100.01, 100.0, _status())
        self.assertFalse(allowed)
        self.assertIn("Position size", reason)

    def test_exact_exposure_cap_is_allowed(self):
        status = _status(total_exposure=70000.0)
        allowed, reason = self._check(100.0, 100.0, status)
        self.assertTrue(allowed, reason)

    def test_remaining_exposure_uses_shared_limit(self):
        status = _status(total_exposure=79000.0)
        self.assertAlmostEqual(risk_service.remaining_exposure(status), 1000.0)

    def test_exposure_budget_exhausted(self):
        status = _status(total_exposure=80000.0)
        self.assertEqual(risk_service.remaining_exposure(status), 0.0)


class TestSizing(unittest.TestCase):
    def test_risk_sizing_capped_by_position_limit(self):
        signal = {"entry_price": 100.0, "stop_loss": 99.0}
        qty = _size_trade(signal, 100000.0, 1.0, 10.0, 100.0)
        self.assertAlmostEqual(qty, 100.0, places=4)

    def test_sizing_respects_remaining_exposure(self):
        signal = {"entry_price": 100.0, "stop_loss": 99.0}
        qty = _size_trade(signal, 100000.0, 1.0, 10.0, 100.0,
                          remaining_exposure=5000.0)
        self.assertAlmostEqual(qty, 50.0, places=4)

    def test_sizing_returns_none_without_exposure_budget(self):
        signal = {"entry_price": 100.0, "stop_loss": 99.0}
        self.assertIsNone(_size_trade(signal, 100000.0, 1.0, 10.0, 100.0,
                                      remaining_exposure=0.0))

    def test_sizing_without_stop_uses_notional_cap(self):
        qty = _size_trade({"entry_price": 50.0}, 100000.0, 1.0, 10.0, 50.0)
        self.assertAlmostEqual(qty, 200.0, places=4)

    def test_high_priced_symbol_never_exceeds_position_cap(self):
        # XAU-sized notional: rounding 6dp upward used to push the gate over.
        qty = _size_trade({"entry_price": 3923.5, "stop_loss": 4001.97},
                          100000.0, 1.2, 10.0, 3923.5)
        notional = qty * 3923.5
        self.assertLessEqual(notional, 10000.0 + 1e-9)
        self.assertLessEqual(notional / 100000.0 * 100, 10.0 + 1e-9)


class TestCentralRiskBoundary(unittest.TestCase):
    def _engine(self):
        from risk.central_risk import CentralRiskEngine
        engine = CentralRiskEngine()
        engine.kill_switch_active = False
        engine.daily_pnl = 0.0
        engine.peak_capital = 100009.95
        engine.current_capital = 100009.95
        engine.positions = {}
        engine.daily_trade_count = {"stock": 0, "forex": 0, "crypto": 0, "commodity": 0}
        return engine

    def test_central_gate_allows_exact_position_cap(self):
        decision = self._engine().approve_trade(
            "forex", "USD/CHF", "SELL", 12210.034429, 0.81908, 100009.95
        )
        self.assertTrue(decision.allowed, decision.reason)

    def test_central_gate_still_rejects_oversized_position(self):
        decision = self._engine().approve_trade(
            "forex", "USD/CHF", "SELL", 12211.0, 0.81908, 100009.95
        )
        self.assertFalse(decision.allowed)
        self.assertIn("Position size", decision.reason)


class _LogDB:
    """Fake ledger that enforces UNIQUE(user_id, signal_id) like the real table."""

    def __init__(self):
        self.rows: list[dict] = []
        self._seen: set[tuple[str, str | None]] = set()

    async def insert(self, table, data):
        key = (data["user_id"], data.get("signal_id"))
        if key in self._seen:
            raise RuntimeError("duplicate key value violates unique constraint")
        self._seen.add(key)
        self.rows.append(dict(data))
        return data


class TestLedgerCompleteness(unittest.TestCase):
    def _write(self, db, user_id, signal_id, reason="exposure limit"):
        signal = {
            "id": signal_id, "symbol": "EUR/USD", "market": "forex",
            "direction": "buy", "confidence": 0.7,
        }
        asyncio.run(_log(db, user_id=user_id, signal=signal, status="skipped",
                         route="paper", reason=reason))

    def test_each_distinct_signal_is_logged(self):
        db = _LogDB()
        self._write(db, "u1", "s1")
        self._write(db, "u1", "s2")
        self.assertEqual(len(db.rows), 2)

    def test_same_signal_is_not_duplicated(self):
        db = _LogDB()
        self._write(db, "u1", "s1")
        self._write(db, "u1", "s1")
        self.assertEqual(len(db.rows), 1)

    def test_same_reason_for_different_signals_is_logged(self):
        db = _LogDB()
        self._write(db, "u1", "s1")
        self._write(db, "u1", "s2")
        self.assertEqual(len(db.rows), 2)


class _ClaimConstraintDB:
    """Fake ledger with the legacy status CHECK constraint (no 'pending')."""

    def __init__(self, allow_pending=False):
        self.allow_pending = allow_pending
        self.rows: list[dict] = []
        self._seen: set[tuple[str, str | None]] = set()

    async def insert(self, table, data):
        key = (data["user_id"], data.get("signal_id"))
        if key in self._seen:
            raise RuntimeError(
                'duplicate key value violates unique constraint "auto_log_user_signal_uq"'
            )
        if data.get("status") == "pending" and not self.allow_pending:
            raise RuntimeError(
                'new row for relation "auto_trade_log" violates check constraint '
                '"auto_trade_log_status_check"'
            )
        self._seen.add(key)
        self.rows.append(dict(data))
        return data


class TestClaimCompatibility(unittest.TestCase):
    def _claim(self, db, sid="s1"):
        signal = {
            "id": sid, "symbol": "EUR/USD", "market": "forex",
            "direction": "buy", "confidence": 0.7,
        }
        return asyncio.run(_claim(db, user_id="u1", signal=signal,
                                  route="paper", quantity=1.0, entry_price=1.1))

    def test_claim_uses_pending_when_constraint_allows_it(self):
        db = _ClaimConstraintDB(allow_pending=True)
        self.assertIsNotNone(self._claim(db))
        self.assertEqual(db.rows[0]["status"], "pending")

    def test_claim_falls_back_when_pending_is_rejected(self):
        db = _ClaimConstraintDB(allow_pending=False)
        self.assertIsNotNone(self._claim(db))
        self.assertEqual(len(db.rows), 1)
        self.assertNotEqual(db.rows[0]["status"], "pending")

    def test_duplicate_claim_is_still_rejected(self):
        db = _ClaimConstraintDB(allow_pending=False)
        self.assertIsNotNone(self._claim(db))
        self.assertIsNone(self._claim(db))


class TestSymbolAllowlist(unittest.TestCase):
    def test_empty_allowlist_allows_every_symbol(self):
        self.assertTrue(symbol_allowed("EUR/USD", []))
        self.assertTrue(symbol_allowed("BTC/USD", normalize_symbols(None)))

    def test_slash_and_case_are_normalized(self):
        allowed = normalize_symbols(["eurusd"])
        self.assertEqual(allowed, ["EURUSD"])
        self.assertTrue(symbol_allowed("EUR/USD", allowed))

    def test_duplicate_spellings_are_collapsed(self):
        self.assertEqual(
            normalize_symbols(["EUR/USD", "eurusd", " EUR-USD "]),
            ["EUR/USD"],
        )

    def test_non_allowlisted_symbol_is_rejected(self):
        self.assertFalse(symbol_allowed("GBP/USD", normalize_symbols(["EUR/USD"])))


class _SettingsDB:
    def __init__(self, unavailable=()):
        self.unavailable = set(unavailable)
        self.current = {
            "id": "s1", "user_id": "u1", "enabled": False, "route": "paper",
            "markets": ["forex"], "per_trade_risk_pct": 1.0,
            "min_confidence": 0.0, "terms": [], "symbols": [],
        }
        self.attempts = []

    async def fetch_one(self, table, filters):
        return dict(self.current)

    async def update(self, table, changes, where=None):
        self.attempts.append(set(changes))
        if self.unavailable & set(changes):
            raise RuntimeError("column does not exist")
        self.current.update(changes)
        return [dict(self.current)]


class TestSettingsFallbacks(unittest.TestCase):
    def test_symbols_save_when_terms_column_is_missing(self):
        db = _SettingsDB(unavailable={"terms"})
        data = AutoTradeSettings(
            enabled=True, route="live", markets=["forex"],
            symbols=["EUR/USD"], terms=["medium"],
        )
        updated = asyncio.run(update_settings(db, "u1", data))
        self.assertEqual(updated["symbols"], ["EUR/USD"])
        self.assertEqual(db.current["symbols"], ["EUR/USD"])

    def test_terms_save_when_symbols_column_is_missing(self):
        db = _SettingsDB(unavailable={"symbols"})
        data = AutoTradeSettings(
            enabled=True, route="live", markets=["forex"],
            symbols=["EUR/USD"], terms=["medium"],
        )
        updated = asyncio.run(update_settings(db, "u1", data))
        self.assertEqual(updated["terms"], ["medium"])
        self.assertEqual(db.current["terms"], ["medium"])

    def test_min_lot_risk_pct_save_falls_back_when_column_is_missing(self):
        db = _SettingsDB(unavailable={"min_lot_risk_pct"})
        data = AutoTradeSettings(
            enabled=True, route="live", markets=["forex"],
            min_lot_risk_pct=25.0,
        )
        updated = asyncio.run(update_settings(db, "u1", data))
        self.assertTrue(updated["enabled"])
        self.assertTrue(db.current["enabled"])
        self.assertNotIn("min_lot_risk_pct", db.current)


class TestAlreadyClosed(unittest.TestCase):
    def test_bridge_no_position_is_already_closed(self):
        self.assertTrue(_already_closed("no open ORQEVA position on EURUSDm to close"))
        self.assertTrue(_already_closed("no closable volume was found on the broker position"))

    def test_other_broker_error_is_not_ignored(self):
        self.assertFalse(_already_closed("MT5 rejected close [10009]: bad price"))


class _StubAdapter:
    def __init__(self, equity):
        self.equity = equity
        self.calls = 0

    def account(self, api_key, api_secret, is_paper):
        self.calls += 1
        return {"equity": self.equity}


class TestBrokerAccountValue(unittest.TestCase):
    def setUp(self):
        order_executor._account_cache.clear()

    def _value(self, adapter, conn):
        with patch.object(order_executor, "get_adapter", return_value=adapter), \
                patch.object(order_executor, "creds", return_value=("key", "secret")):
            return asyncio.run(order_executor.broker_account_value(conn))

    def test_value_is_cached_per_connection(self):
        adapter = _StubAdapter(1234.0)
        conn = {"id": "c1", "exchange": "exness", "is_paper": False}
        self.assertEqual(self._value(adapter, conn), 1234.0)
        self.assertEqual(self._value(adapter, conn), 1234.0)
        self.assertEqual(adapter.calls, 1)

    def test_connections_do_not_share_a_cache_entry(self):
        first = _StubAdapter(1234.0)
        second = _StubAdapter(999.0)
        self.assertEqual(self._value(first, {"id": "c1", "exchange": "exness"}), 1234.0)
        self.assertEqual(self._value(second, {"id": "c2", "exchange": "exness"}), 999.0)
        self.assertEqual(first.calls, 1)
        self.assertEqual(second.calls, 1)

    def test_unreadable_snapshot_is_none(self):
        self.assertIsNone(self._value(None, {"id": "c1", "exchange": "exness"}))
        self.assertIsNone(asyncio.run(order_executor.broker_account_value(None)))


class _MarketAdapter:
    def __init__(self, markets):
        self.markets = markets


_ADAPTERS = {
    "bybit": _MarketAdapter(["crypto"]),
    "exness": _MarketAdapter(["forex", "commodity"]),
}


def _get_adapter(name):
    return _ADAPTERS.get(name)


class _AutoTradeDB:
    """Minimal SupabaseDB stand-in for execute_for_signal."""

    def __init__(self, conns):
        self.conns = list(conns)
        self.rows: list[dict] = []

    async def fetch_all(self, table, where=None, order=None, **kwargs):
        if table == EXCHANGE_CONNECTIONS:
            return list(self.conns)
        return []

    async def fetch_one(self, table, filters=None, **kwargs):
        return None

    async def insert(self, table, data):
        self.rows.append(dict(data))
        return dict(data)

    async def update(self, table, changes, where=None):
        updated = []
        for row in self.rows:
            if where and row.get("id") == where.get("id"):
                row.update(changes)
                updated.append(dict(row))
        return updated


class TestRouteIsolation(unittest.TestCase):
    USER = {"id": "u1", "is_active": True, "tier": "vip"}
    BYBIT_PAPER = {
        "id": "bybit-paper", "user_id": "u1", "exchange": "bybit",
        "is_paper": True, "is_active": True, "connected_at": "2026-12-19T07:34:09Z",
    }
    EXNESS_LIVE = {
        "id": "exness-live", "user_id": "u1", "exchange": "exness",
        "is_paper": False, "is_active": True, "connected_at": "2026-12-17T21:39:19Z",
    }

    def _signal(self, market):
        crypto = market == "crypto"
        return {
            "id": f"sig-{market}", "symbol": "BTC/USD" if crypto else "EUR/USD",
            "market": market, "direction": "buy", "confidence": 0.8, "term": "medium",
            "entry_price": 50000.0 if crypto else 1.1,
            "stop_loss": 49000.0 if crypto else 1.09,
            "take_profit": 52000.0 if crypto else 1.12,
            "data_source": "live", "strategy": "Momentum Surge",
        }

    def _run(self, route, market, conns):
        db = _AutoTradeDB(conns)
        signal = self._signal(market)
        settings = [{
            "user_id": "u1", "enabled": True, "route": route,
            "markets": ["forex", "crypto", "stock", "commodity"],
            "per_trade_risk_pct": 1.0, "min_confidence": 0.0,
            "terms": [], "symbols": [],
        }]
        placed = AsyncMock(return_value={
            "status": "filled", "is_demo": route == "paper", "venue": "broker",
            "trade_id": "t1", "entry_price": signal["entry_price"], "warning": None,
        })
        with patch.object(order_executor, "get_adapter", side_effect=_get_adapter), \
                patch.object(auto_trade_service, "place_and_record", placed), \
                patch.object(auto_trade_service, "broker_account_value",
                             AsyncMock(return_value=100000.0)), \
                patch.object(auto_trade_service, "_notify", AsyncMock()), \
                patch.object(auto_trade_service.risk_service, "get_risk_status",
                             AsyncMock(return_value=_status())), \
                patch.object(auto_trade_service.risk_service, "pre_trade_check",
                             AsyncMock(return_value=(True, "ok"))), \
                patch.object(auto_trade_service.central, "approve_trade",
                             return_value=SimpleNamespace(allowed=True)):
            asyncio.run(auto_trade_service.execute_for_signal(
                db, signal, settings, {"u1": self.USER}))
        return db, placed

    def test_active_connection_filters_by_paper_flag(self):
        db = _AutoTradeDB([self.BYBIT_PAPER, self.EXNESS_LIVE])
        with patch.object(order_executor, "get_adapter", side_effect=_get_adapter):
            paper = asyncio.run(order_executor.active_connection(
                db, "u1", "crypto", is_paper=True))
            live = asyncio.run(order_executor.active_connection(
                db, "u1", "crypto", is_paper=False))
        self.assertEqual(paper["id"], "bybit-paper")
        self.assertIsNone(live)

    def test_live_route_skips_crypto_when_only_paper_connection_exists(self):
        db, placed = self._run("live", "crypto", [self.BYBIT_PAPER, self.EXNESS_LIVE])
        placed.assert_not_awaited()
        row = db.rows[-1]
        self.assertEqual(row["status"], "skipped")
        self.assertEqual(row["reason"], "no validated live crypto connection")
        self.assertEqual(row["route"], "live")

    def test_live_route_uses_live_exness_for_forex(self):
        db, placed = self._run("live", "forex", [self.BYBIT_PAPER, self.EXNESS_LIVE])
        placed.assert_awaited_once()
        kwargs = placed.await_args.kwargs
        self.assertEqual(kwargs["route"], "live")
        self.assertEqual(kwargs["conn"]["id"], "exness-live")
        self.assertEqual(db.rows[-1]["status"], "placed")

    def test_paper_route_uses_paper_bybit_for_crypto(self):
        db, placed = self._run("paper", "crypto", [self.BYBIT_PAPER, self.EXNESS_LIVE])
        kwargs = placed.await_args.kwargs
        self.assertEqual(kwargs["route"], "paper")
        self.assertEqual(kwargs["conn"]["id"], "bybit-paper")
        self.assertEqual(db.rows[-1]["status"], "placed")

    def test_paper_route_never_uses_live_connection(self):
        for market in ("forex", "commodity"):
            db, placed = self._run("paper", market, [self.BYBIT_PAPER, self.EXNESS_LIVE])
            kwargs = placed.await_args.kwargs
            self.assertEqual(kwargs["route"], "paper")
            self.assertIsNone(kwargs["conn"])


class _FakeMT5Adapter:
    needs_server = True
    markets = ["forex", "commodity", "crypto", "stock"]

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def size_order(self, api_key, api_secret, is_paper, **kwargs):
        self.calls.append(dict(kwargs))
        if self.responses:
            return dict(self.responses.pop(0))
        return {"ok": False, "feasible": False, "detail": "no response"}


class TestMt5MinLotFallback(unittest.TestCase):
    USER = {"id": "u1", "is_active": True, "tier": "vip"}
    CONN = {
        "id": "exness-live", "user_id": "u1", "exchange": "exness",
        "is_paper": False, "is_active": True,
        "connected_at": "2026-12-17T21:39:19Z",
    }

    def _signal(self):
        return {
            "id": "sig-fx", "symbol": "EUR/USD", "market": "forex",
            "direction": "buy", "confidence": 0.8, "term": "medium",
            "entry_price": 1.10, "stop_loss": 1.08, "take_profit": 1.14,
            "data_source": "live", "strategy": "Momentum Surge",
        }

    def _status(self, equity, open_positions=0, trades_today=0):
        status = _status(account_value=equity)
        status["open_positions"] = open_positions
        status["trades_today"] = trades_today
        status["max_daily_trades"] = 1
        status["daily_loss_limit"] = round(equity * 0.5, 2)
        return status

    def _run(self, responses, *, equity=10.0, open_positions=0, trades_today=0,
             margin_free=9.0, min_lot_risk_pct=50.0, per_trade_risk_pct=1.0):
        db = _AutoTradeDB([self.CONN])
        signal = self._signal()
        settings = [{
            "user_id": "u1", "enabled": True, "route": "live",
            "markets": ["forex", "crypto", "stock", "commodity"],
            "per_trade_risk_pct": per_trade_risk_pct,
            "min_lot_risk_pct": min_lot_risk_pct,
            "min_confidence": 0.0, "terms": [], "symbols": [],
        }]
        adapter = _FakeMT5Adapter(responses)
        snapshot = {
            "equity": equity, "balance": equity, "margin_free": margin_free,
            "leverage": 500, "open_trade_count": open_positions, "currency": "USD",
        }
        placed = AsyncMock(return_value={
            "status": "filled", "is_demo": False, "venue": "Exness",
            "trade_id": "t1", "entry_price": signal["entry_price"], "warning": None,
        })
        gate = AsyncMock(return_value=(True, "ok"))
        central_mock = MagicMock(return_value=SimpleNamespace(allowed=True))
        with patch.object(order_executor, "get_adapter", return_value=adapter), \
                patch.object(order_executor, "creds", return_value=("key", "secret")), \
                patch.object(auto_trade_service, "broker_account_snapshot",
                             AsyncMock(return_value=snapshot)), \
                patch.object(auto_trade_service, "broker_account_value",
                             AsyncMock(return_value=None)), \
                patch.object(auto_trade_service, "place_and_record", placed), \
                patch.object(auto_trade_service, "_notify", AsyncMock()), \
                patch.object(auto_trade_service.risk_service, "get_risk_status",
                             AsyncMock(return_value=self._status(
                                 equity, open_positions, trades_today))), \
                patch.object(auto_trade_service.risk_service, "pre_trade_check", gate), \
                patch.object(auto_trade_service.central, "approve_trade", central_mock):
            asyncio.run(auto_trade_service.execute_for_signal(
                db, signal, settings, {"u1": self.USER}))
        return db, placed, adapter, gate, central_mock

    def test_normal_sizing_below_minimum_uses_minimum_lot_fallback(self):
        db, placed, adapter, gate, central = self._run([
            {"ok": True, "feasible": False, "feasible_reason": None,
             "reason": "quantity is below the broker minimum (0.01 lots / 1000 units)"},
            {"ok": True, "feasible": True, "reason": None, "lots": 0.01,
             "units": 1000, "stop_loss": 1.095, "take_profit": 1.14,
             "expected_loss": 5.0, "expected_profit": 40.0,
             "margin_required": 2.0, "margin_free": 9.0},
        ])
        placed.assert_awaited_once()
        kwargs = placed.await_args.kwargs
        self.assertEqual(kwargs["route"], "live")
        self.assertEqual(kwargs["conn"]["id"], "exness-live")
        self.assertAlmostEqual(kwargs["quantity"], 1000.0)
        self.assertAlmostEqual(kwargs["stop_loss"], 1.095)
        self.assertAlmostEqual(kwargs["take_profit"], 1.14)
        self.assertEqual(len(adapter.calls), 2)
        self.assertIn("quantity_units", adapter.calls[0])
        self.assertNotIn("quantity_units", adapter.calls[1])
        self.assertAlmostEqual(adapter.calls[1]["risk_amount"], 5.0)
        gate.assert_not_awaited()
        central.assert_not_called()
        row = db.rows[-1]
        self.assertEqual(row["status"], "placed")
        self.assertIn("min-lot mode", row["reason"])
        self.assertIn("stop 1.08->1.095", row["reason"])

    def test_fallback_never_upsizes_above_minimum_lot(self):
        _, placed, adapter, _, _ = self._run([
            {"ok": True, "feasible": False,
             "reason": "quantity is below the broker minimum"},
            {"ok": True, "feasible": True, "lots": 0.01, "units": 1000,
             "stop_loss": 1.09, "take_profit": 1.14, "expected_loss": 4.0,
             "margin_required": 2.0, "margin_free": 9.0},
        ], equity=100.0, margin_free=98.0)
        self.assertAlmostEqual(adapter.calls[1]["risk_amount"], 50.0)
        self.assertAlmostEqual(placed.await_args.kwargs["quantity"], 1000.0)

    def test_infeasible_fallback_is_skipped_without_ordering(self):
        db, placed, _, gate, central = self._run([
            {"ok": True, "feasible": False,
             "reason": "quantity is below the broker minimum"},
            {"ok": True, "feasible": False,
             "reason": "risk budget is too small for the broker's minimum stop distance"},
        ])
        placed.assert_not_awaited()
        gate.assert_not_awaited()
        central.assert_not_called()
        row = db.rows[-1]
        self.assertEqual(row["status"], "skipped")
        self.assertIn("minimum stop distance", row["reason"])

    def test_fallback_stops_when_one_position_is_already_open(self):
        db, placed, _, gate, central = self._run([
            {"ok": True, "feasible": False,
             "reason": "quantity is below the broker minimum"},
            {"ok": True, "feasible": True, "lots": 0.01, "units": 1000,
             "stop_loss": 1.09, "take_profit": 1.14, "expected_loss": 4.0,
             "margin_required": 2.0, "margin_free": 9.0},
        ], open_positions=1)
        placed.assert_not_awaited()
        gate.assert_not_awaited()
        central.assert_not_called()
        row = db.rows[-1]
        self.assertEqual(row["status"], "skipped")
        self.assertIn("One open position at a time", row["reason"])

    def test_normal_mt5_sizing_keeps_existing_risk_gates(self):
        response = {
            "ok": True, "feasible": True, "reason": None, "lots": 0.09,
            "units": 9000.0, "stop_loss": 1.08, "take_profit": 1.14,
            "expected_loss": 180.0, "margin_required": 2000.0,
            "margin_free": 90000.0,
        }
        db, placed, adapter, gate, central = self._run(
            [response], equity=100000.0, margin_free=90000.0,
            per_trade_risk_pct=1.0,
        )
        placed.assert_awaited_once()
        self.assertEqual(len(adapter.calls), 1)
        self.assertIn("quantity_units", adapter.calls[0])
        self.assertAlmostEqual(placed.await_args.kwargs["quantity"], 9000.0)
        gate.assert_awaited_once()
        central.assert_called_once()
        row = db.rows[-1]
        self.assertEqual(row["status"], "placed")
        self.assertEqual(row["reason"], "ok")


class TestMinLotRiskGate(unittest.TestCase):
    def setUp(self):
        self.status = _status(account_value=20.0)
        self.status["max_daily_trades"] = 1
        self.status["daily_loss_limit"] = 10.0

    def test_allows_loss_at_the_cap(self):
        ok, reason = risk_service.pre_trade_check_min_lot(
            self.status, 10.0, 10.0, margin_required=5.0, margin_free=18.0)
        self.assertTrue(ok, reason)

    def test_rejects_loss_over_the_cap(self):
        ok, reason = risk_service.pre_trade_check_min_lot(
            self.status, 10.01, 10.0, margin_required=5.0, margin_free=18.0)
        self.assertFalse(ok)
        self.assertIn("exceeds", reason)

    def test_rejects_second_open_position_even_with_larger_max_positions(self):
        self.status["max_positions"] = 10
        self.status["open_positions"] = 1
        ok, reason = risk_service.pre_trade_check_min_lot(
            self.status, 5.0, 10.0, margin_required=5.0, margin_free=18.0)
        self.assertFalse(ok)
        self.assertIn("One open position at a time", reason)

    def test_rejects_when_broker_reports_open_position(self):
        ok, reason = risk_service.pre_trade_check_min_lot(
            self.status, 5.0, 10.0, margin_required=5.0, margin_free=18.0,
            broker_open_positions=1)
        self.assertFalse(ok)
        self.assertIn("One open position at a time", reason)

    def test_rejects_insufficient_margin(self):
        ok, reason = risk_service.pre_trade_check_min_lot(
            self.status, 5.0, 10.0, margin_required=9.5, margin_free=10.0)
        self.assertFalse(ok)
        self.assertIn("Free margin", reason)

    def test_rejects_after_daily_trade_limit(self):
        self.status["trades_today"] = 1
        ok, reason = risk_service.pre_trade_check_min_lot(
            self.status, 5.0, 10.0, margin_required=5.0, margin_free=18.0)
        self.assertFalse(ok)
        self.assertIn("Daily trade limit", reason)

    def test_rejects_when_kill_switch_is_active(self):
        self.status["kill_switch_active"] = True
        ok, reason = risk_service.pre_trade_check_min_lot(
            self.status, 5.0, 10.0, margin_required=5.0, margin_free=18.0)
        self.assertFalse(ok)
        self.assertIn("Kill switch", reason)


class TestReadinessEndpoint(unittest.TestCase):
    def test_readiness_previews_min_lot_without_trading(self):
        from backend.api import auto_trade as auto_api

        conn = TestMt5MinLotFallback.CONN
        db = _AutoTradeDB([conn])
        adapter = _FakeMT5Adapter([{
            "ok": True, "feasible": True, "lots": 0.01, "units": 1000.0,
            "stop_loss": 1.095, "take_profit": 1.11, "expected_loss": 5.0,
            "margin_required": 2.2, "margin_free": 18.0, "leverage": 500,
        }])
        settings = {
            "enabled": True, "route": "live", "markets": ["forex"],
            "per_trade_risk_pct": 1.0, "min_lot_risk_pct": 50.0,
            "min_confidence": 0.0, "terms": [], "symbols": [],
        }
        with patch.object(auto_api.auto_trade_service, "get_or_create_settings",
                          AsyncMock(return_value=settings)), \
                patch.object(auto_api, "check_rate_limit"), \
                patch.object(order_executor, "get_adapter", return_value=adapter), \
                patch.object(order_executor, "creds", return_value=("key", "secret")), \
                patch.object(order_executor, "live_price", AsyncMock(return_value=1.10)), \
                patch.object(order_executor, "broker_account_snapshot", AsyncMock(return_value={
                    "equity": 20.0, "balance": 20.0, "margin_free": 18.0,
                    "leverage": 500, "open_trade_count": 0, "currency": "USD",
                })):
            result = asyncio.run(auto_api.get_readiness(
                symbol="EUR/USD", side="buy", stop_pips=50.0,
                db=db, user={"id": "u1", "tier": "vip"},
            ))
        self.assertEqual(len(result["connections"]), 1)
        preview = result["connections"][0]
        self.assertTrue(preview["feasible"], preview.get("reason"))
        self.assertEqual(preview["equity"], 20.0)
        self.assertEqual(preview["risk_cap"], 10.0)
        self.assertAlmostEqual(adapter.calls[0]["stop_loss"], 1.095, places=5)
        self.assertAlmostEqual(adapter.calls[0]["risk_amount"], 10.0)
        self.assertEqual(db.rows, [])


class TestBridgeMinLotHelpers(unittest.TestCase):
    def test_symbol_aliases_are_probed_before_original(self):
        from bridge.mt5_bridge import symbol_candidates
        candidates = symbol_candidates("BRENT", "m")
        self.assertEqual(candidates[0], "XBRUSD")
        self.assertIn("XBRUSDm", candidates)
        self.assertIn("BRENTm", candidates)
        self.assertLess(candidates.index("XBRUSDm"), candidates.index("BRENTm"))

    def test_scale_stop_tightens_a_buy_stop_to_the_budget(self):
        from bridge.mt5_bridge import scale_stop
        stop, ok, reason = scale_stop("buy", 1.10, 1.08, 5.0, 20.0, 0.0005, 5)
        self.assertTrue(ok, reason)
        self.assertAlmostEqual(stop, 1.095, places=5)

    def test_scale_stop_tightens_a_sell_stop_to_the_budget(self):
        from bridge.mt5_bridge import scale_stop
        stop, ok, reason = scale_stop("sell", 1.10, 1.12, 5.0, 20.0, 0.0005, 5)
        self.assertTrue(ok, reason)
        self.assertAlmostEqual(stop, 1.105, places=5)

    def test_scale_stop_rejects_a_budget_inside_minimum_distance(self):
        from bridge.mt5_bridge import scale_stop
        stop, ok, reason = scale_stop("buy", 1.10, 1.08, 0.01, 20.0, 0.0005, 5)
        self.assertFalse(ok)
        self.assertAlmostEqual(stop, 1.08, places=5)
        self.assertIn("minimum stop distance", reason)


class TestBridgeSizeOrder(unittest.TestCase):
    def _run(self, **kwargs):
        from bridge import mt5_bridge
        info = SimpleNamespace(
            digits=5, point=0.0001, trade_stops_level=5, trade_contract_size=100000,
            volume_min=0.01, volume_max=100.0, volume_step=0.01,
        )
        mt = SimpleNamespace(
            ORDER_TYPE_BUY=0,
            ORDER_TYPE_SELL=1,
            symbol_info_tick=lambda symbol: SimpleNamespace(ask=1.10, bid=1.0999),
            order_calc_profit=lambda order_type, symbol, lots, price, close: (
                (close - price) if order_type == 0 else (price - close)
            ) * 100000 * lots,
            order_calc_margin=lambda order_type, symbol, lots, price: price * 100000 * lots / 500,
        )
        body = mt5_bridge.SizeBody(
            login="12345", password="secret", symbol="EUR/USD", side="buy",
            stop_loss=1.08, take_profit=1.14, **kwargs,
        )
        with patch.object(mt5_bridge, "resolve_symbol", return_value=("EURUSDm", info)), \
                patch.object(mt5_bridge, "_account_payload", return_value={
                    "equity": 20.0, "balance": 20.0, "margin_free": 18.0,
                    "currency": "USD", "leverage": 500,
                }):
            return mt5_bridge._size_order(mt, body)

    def test_risk_mode_tightens_stop_to_fit_cap(self):
        result = self._run(risk_amount=5.0)
        self.assertTrue(result["ok"])
        self.assertTrue(result["feasible"], result.get("reason"))
        self.assertAlmostEqual(result["lots"], 0.01)
        self.assertAlmostEqual(result["units"], 1000.0)
        self.assertAlmostEqual(result["stop_loss"], 1.095, places=5)
        self.assertAlmostEqual(result["expected_loss"], 5.0, places=2)
        self.assertAlmostEqual(result["margin_required"], 2.2, places=2)

    def test_risk_mode_uses_only_minimum_lot(self):
        result = self._run(risk_amount=50.0)
        self.assertTrue(result["feasible"], result.get("reason"))
        self.assertAlmostEqual(result["lots"], 0.01)
        self.assertAlmostEqual(result["stop_loss"], 1.08, places=5)
        self.assertAlmostEqual(result["expected_loss"], 20.0, places=2)

    def test_quantity_mode_reports_below_minimum(self):
        result = self._run(quantity_units=5.0)
        self.assertTrue(result["ok"])
        self.assertFalse(result["feasible"])
        self.assertIn("below the broker minimum", result["reason"])

    def test_quantity_mode_sizes_valid_units(self):
        result = self._run(quantity_units=1000.0)
        self.assertTrue(result["feasible"], result.get("reason"))
        self.assertAlmostEqual(result["lots"], 0.01)
        self.assertAlmostEqual(result["units"], 1000.0)


if __name__ == "__main__":
    unittest.main()
