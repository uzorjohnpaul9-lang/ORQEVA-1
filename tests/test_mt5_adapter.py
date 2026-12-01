from backend.config import settings
from backend.exchanges import get_adapter
from backend.exchanges.mt5_adapter import GenericMT5Adapter


def test_generic_mt5_registered():
    adapter = get_adapter("mt5")
    assert isinstance(adapter, GenericMT5Adapter)
    assert {"forex", "commodity"} <= set(adapter.markets)
    assert adapter.supports_order_routing and adapter.supports_position_close


def test_generic_mt5_uses_generic_env(monkeypatch):
    monkeypatch.setattr(settings, "MT5_BRIDGE_URL", "https://mt5.example")
    monkeypatch.setattr(settings, "MT5_BRIDGE_TOKEN", "tok")
    adapter = GenericMT5Adapter()
    url, headers = adapter._endpoint()
    assert url == "https://mt5.example"
    assert headers == {"X-Bridge-Token": "tok"}


def test_generic_mt5_credentials_fallback(monkeypatch):
    monkeypatch.setattr(settings, "MT5_DEFAULT_SERVER", "Broker-MT5Demo")
    assert GenericMT5Adapter.split_credentials("12345") == ("12345", "Broker-MT5Demo")
