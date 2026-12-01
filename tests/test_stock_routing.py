import pytest

from backend.services.order_executor import active_connection, preferred_stock_exchange


class _FakeDB:
    def __init__(self, conns):
        self.conns = conns

    async def fetch_all(self, *args, **kwargs):
        return self.conns


def test_preferred_stock_exchange():
    assert preferred_stock_exchange("AAPL") == "alpaca"
    assert preferred_stock_exchange("VOD.L") == "ibkr"
    assert preferred_stock_exchange("7203.T") == "ibkr"


@pytest.mark.asyncio
async def test_active_connection_routes_by_symbol():
    conns = [
        {"id": "1", "exchange": "ibkr", "is_active": True},
        {"id": "2", "exchange": "alpaca", "is_active": True},
    ]
    db = _FakeDB(conns)

    global_conn = await active_connection(db, "u", "stock", symbol="VOD.L")
    us_conn = await active_connection(db, "u", "stock", symbol="AAPL")

    assert global_conn["id"] == "1"
    assert us_conn["id"] == "2"


@pytest.mark.asyncio
async def test_active_connection_honors_existing_trade_venue():
    conns = [
        {"id": "1", "exchange": "ibkr", "is_active": True},
        {"id": "2", "exchange": "alpaca", "is_active": True},
    ]
    db = _FakeDB(conns)

    conn = await active_connection(
        db, "u", "stock", symbol="AAPL", preferred_exchange="ibkr"
    )
    assert conn["id"] == "1"
