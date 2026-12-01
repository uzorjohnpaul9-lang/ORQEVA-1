import pytest

import backend.exchanges.ibkr_adapter as ibkr_adapter
from backend.db.schemas import ExchangeConnect
from backend.exchanges import get_adapter
from bridge.ibkr_bridge import symbol_spec


class _Response:
    status_code = 200
    text = ""

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def test_ibkr_symbol_spec():
    assert symbol_spec("AAPL") == ("AAPL", "SMART", "USD")
    assert symbol_spec("VOD.GB") == ("VOD", "LSE", "GBP")
    assert symbol_spec("7203.JP") == ("7203", "TSEJPY", "JPY")


def test_ibkr_adapter_registered_without_secret():
    adapter = get_adapter("ibkr")
    assert adapter is not None
    assert adapter.needs_secret is False
    assert adapter.markets == ["stock"]


def test_ibkr_account_id_can_be_short():
    assert ExchangeConnect(exchange="ibkr", api_key="DU12345").api_key == "DU12345"
    with pytest.raises(ValueError):
        ExchangeConnect(exchange="kraken", api_key="SHORT")


def test_ibkr_adapter_validate_and_order_payload(monkeypatch):
    monkeypatch.setattr(ibkr_adapter.settings, "IBKR_BRIDGE_URL", "https://ibkr.example")
    monkeypatch.setattr(ibkr_adapter.settings, "IBKR_BRIDGE_TOKEN", "bridge-token")
    monkeypatch.setattr(ibkr_adapter.settings, "IBKR_ACCOUNT_ID", "")
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append((url, json, headers))
        if url.endswith("/validate"):
            return _Response({
                "ok": True,
                "account": {"account_id": "DU1234567", "paper": True},
            })
        return _Response({"ok": True, "broker_order_id": "42", "protective": "bracket"})

    monkeypatch.setattr(ibkr_adapter.requests, "post", fake_post)
    adapter = ibkr_adapter.IBKRAdapter()

    validation = adapter.validate("DU1234567", "", True)
    result = adapter.place_order(
        "DU1234567", "", True,
        symbol="vod.gb", side="buy", quantity=10,
        stop_loss=90, take_profit=110,
    )

    assert validation["ok"] is True
    assert result["broker_order_id"] == "42"
    assert calls[0][1] == {"account": "DU1234567", "paper": True}
    assert calls[1][1]["symbol"] == "VOD.GB"
    assert calls[1][1]["quantity_units"] == 10.0
    assert calls[1][2] == {"X-Bridge-Token": "bridge-token"}
    assert all("password" not in payload for _, payload, _ in calls)
