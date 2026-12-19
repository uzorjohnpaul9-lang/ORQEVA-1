import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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


if __name__ == "__main__":
    unittest.main()
