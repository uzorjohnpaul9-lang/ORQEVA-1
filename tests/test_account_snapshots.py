import asyncio
import unittest
from unittest.mock import patch

from backend.services import account_snapshot_service as snapshots


class FakeDB:
    def __init__(self):
        self.tables = {}

    @property
    def rows(self):
        return self.tables.setdefault("broker_account_snapshots", [])

    async def insert(self, table, data):
        row = dict(data)
        self.tables.setdefault(table, []).append(row)
        return row

    async def fetch_all(self, table, where=None, order=None, limit=None, offset=None,
                        columns="*"):
        where = where or {}
        rows = [
            dict(r) for r in self.tables.get(table, [])
            if all(k in r and r.get(k) == v for k, v in where.items())
        ]
        if order:
            field, _, direction = order.partition(".")
            rows.sort(key=lambda r: r.get(field) or "", reverse=direction.lower() == "desc")
        if limit is not None:
            rows = rows[:limit]
        return rows


class StubAdapter:
    def __init__(self, snapshot=None, error=None):
        self.snapshot = snapshot
        self.error = error
        self.calls = 0

    def account(self, api_key, api_secret, is_paper):
        self.calls += 1
        if self.error:
            raise self.error
        return self.snapshot or {}


class TestSnapshotRow(unittest.TestCase):
    def test_derives_unrealized_pnl_when_adapter_omits_it(self):
        row = snapshots._snapshot_row(
            {"id": "c1", "user_id": "u1", "exchange": "exness", "is_paper": False},
            {
                "account_id": 123,
                "currency": "USD",
                "environment": "real",
                "balance": "1000",
                "equity": "1250",
                "open_trade_count": "2",
            },
        )
        self.assertEqual(row["account_id"], "123")
        self.assertEqual(row["balance"], 1000.0)
        self.assertEqual(row["equity"], 1250.0)
        self.assertEqual(row["unrealized_pl"], 250.0)
        self.assertEqual(row["open_positions"], 2)
        self.assertFalse(row["is_paper"])

    def test_invalid_numbers_are_ignored(self):
        row = snapshots._snapshot_row(
            {"id": "c1", "user_id": "u1", "exchange": "exness", "is_paper": False},
            {"balance": "n/a", "equity": float("nan")},
        )
        self.assertIsNone(row["balance"])
        self.assertIsNone(row["equity"])
        self.assertIsNone(row["unrealized_pl"])


class TestCapture(unittest.TestCase):
    def setUp(self):
        snapshots.reset_cache()

    def test_capture_persists_adapter_snapshot(self):
        db = FakeDB()
        adapter = StubAdapter({"balance": 500, "equity": 510, "open_trade_count": 1})
        conn = {"id": "c1", "user_id": "u1", "exchange": "exness", "is_paper": False}
        with patch.object(snapshots, "get_adapter", return_value=adapter), \
                patch.object(snapshots, "connection_secret_fields", return_value=("123", "pw")):
            row = asyncio.run(snapshots.capture_connection(db, conn))
        self.assertIsNotNone(row)
        self.assertEqual(len(db.rows), 1)
        self.assertEqual(db.rows[0]["equity"], 510.0)
        self.assertEqual(adapter.calls, 1)

    def test_adapter_failure_returns_none(self):
        db = FakeDB()
        adapter = StubAdapter(error=RuntimeError("bridge offline"))
        conn = {"id": "c1", "user_id": "u1", "exchange": "exness", "is_paper": False}
        with patch.object(snapshots, "get_adapter", return_value=adapter), \
                patch.object(snapshots, "connection_secret_fields", return_value=("123", "pw")):
            row = asyncio.run(snapshots.capture_connection(db, conn))
        self.assertIsNone(row)
        self.assertEqual(db.rows, [])


class TestOverview(unittest.TestCase):
    def setUp(self):
        snapshots.reset_cache()

    def _db(self):
        db = FakeDB()
        db.tables["exchange_connections"] = [
            {"id": "c1", "user_id": "u1", "exchange": "exness",
             "is_paper": False, "is_active": True, "connected_at": "2026-12-01T00:00:00Z"},
            {"id": "c2", "user_id": "u1", "exchange": "exness",
             "is_paper": True, "is_active": True, "connected_at": "2026-12-01T00:00:00Z"},
        ]
        db.tables["broker_account_snapshots"] = [
            {
                "id": "1", "user_id": "u1", "connection_id": "c1", "exchange": "exness",
                "account_id": "123", "currency": "USD", "environment": "real",
                "is_paper": False, "balance": 900, "equity": 900,
                "unrealized_pl": 0, "open_positions": 0,
                "captured_at": "2026-12-07T10:00:00Z",
            },
            {
                "id": "2", "user_id": "u1", "connection_id": "c1", "exchange": "exness",
                "account_id": "123", "currency": "USD", "environment": "real",
                "is_paper": False, "balance": 1000, "equity": 1100,
                "unrealized_pl": 100, "open_positions": 1,
                "captured_at": "2026-12-07T10:05:00Z",
            },
            {
                "id": "3", "user_id": "u1", "connection_id": "c2", "exchange": "exness",
                "account_id": "999", "currency": "USD", "environment": "demo",
                "is_paper": True, "balance": 5000, "equity": 5000,
                "unrealized_pl": 0, "open_positions": 0,
                "captured_at": "2026-12-07T10:06:00Z",
            },
        ]
        return db

    def test_totals_only_include_live_accounts(self):
        overview = asyncio.run(snapshots.account_overview(self._db(), "u1"))
        self.assertEqual(len(overview["accounts"]), 2)
        self.assertEqual(overview["totals"]["accounts"], 1)
        self.assertEqual(overview["totals"]["currency"], "USD")
        self.assertEqual(overview["totals"]["equity"], 1100.0)
        self.assertEqual(overview["totals"]["balance"], 1000.0)
        self.assertEqual(overview["totals"]["unrealized_pl"], 100.0)
        self.assertEqual(overview["totals"]["tracked_pnl"], 200.0)

    def test_history_is_oldest_first(self):
        result = asyncio.run(snapshots.account_history(self._db(), "u1", "c1"))
        equities = [p["equity"] for p in result["points"]]
        self.assertEqual(equities, [900.0, 1100.0])

    def test_refresh_skips_recent_snapshots_unless_forced(self):
        db = FakeDB()
        db.tables["exchange_connections"] = [
            {"id": "c1", "user_id": "u1", "exchange": "exness",
             "is_paper": False, "is_active": True},
        ]
        adapter = StubAdapter({"balance": 500, "equity": 510})
        with patch.object(snapshots, "get_adapter", return_value=adapter), \
                patch.object(snapshots, "connection_secret_fields", return_value=("123", "pw")):
            first = asyncio.run(snapshots.refresh_all(db, force=True))
            second = asyncio.run(snapshots.refresh_all(db))
        self.assertEqual(first["captured"], 1)
        self.assertEqual(second["captured"], 0)


if __name__ == "__main__":
    unittest.main()
