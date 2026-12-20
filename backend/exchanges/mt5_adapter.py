import importlib
from typing import Any

import requests

from backend.config import settings
from backend.exchanges.base import BaseAdapter

_TIMEOUT = 45


class MT5Adapter(BaseAdapter):
    markets = ["forex", "commodity"]
    needs_secret = True
    supports_order_routing = True
    supports_position_close = True

    key_label = "MT5 account"
    key_hint = "Your MT5 account number"
    secret_label = "MT5 password"
    needs_server = True
    server_label = "MT5 server"
    server_hint = "From the MT5 login window"

    profile_label = "MT5"
    bridge_url_env = "MT5_BRIDGE_URL"
    bridge_token_env = "MT5_BRIDGE_TOKEN"
    default_server_env = "MT5_DEFAULT_SERVER"
    requests_module = "backend.exchanges.mt5_adapter"

    @property
    def requests(self):
        return importlib.import_module(self.requests_module).requests

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        return "".join(ch for ch in (symbol or "") if ch not in "/- ").strip()

    @classmethod
    def _setting(cls, name: str) -> str:
        value = getattr(settings, name, None)
        return str(value or "").strip()

    @classmethod
    def split_credentials(cls, api_key: str, server: str = "") -> tuple[str, str]:
        raw = (api_key or "").strip()
        login, _sep, embedded = raw.partition("|")
        resolved = ((server or "").strip() or embedded.strip()
                    or cls._setting(cls.default_server_env))
        if not login.strip():
            raise RuntimeError(f"{cls.profile_label} account number is required")
        if not resolved:
            raise RuntimeError(
                f"{cls.profile_label} MT5 server is required (for example {cls.profile_label}-MT5Real)"
            )
        return login.strip(), resolved

    def _endpoint(self) -> tuple[str, dict[str, str]]:
        url = self._setting(self.bridge_url_env).rstrip("/")
        token = self._setting(self.bridge_token_env)
        if not url:
            raise RuntimeError(f"{self.bridge_url_env} is not configured on the backend")
        if not token:
            raise RuntimeError(f"{self.bridge_token_env} is not configured on the backend")
        return url, {"X-Bridge-Token": token}

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url, headers = self._endpoint()
        r = self.requests.post(f"{url}{path}", json=payload, headers=headers,
                               timeout=_TIMEOUT)
        try:
            body = r.json()
        except ValueError:
            raise RuntimeError(f"bridge HTTP {r.status_code}: {r.text[:120]}")
        if r.status_code >= 400:
            detail = body.get("detail") if isinstance(body, dict) else body
            raise RuntimeError(f"bridge HTTP {r.status_code}: {str(detail)[:150]}")
        return body

    def _session(self, api_key: str, api_secret: str) -> dict[str, Any]:
        login, server = self.split_credentials(api_key)
        if not api_secret:
            raise RuntimeError(f"{self.profile_label} MT5 password is required")
        return {"login": login, "password": api_secret, "server": server}

    def _validate(self, api_key: str, api_secret: str, is_paper: bool) -> dict:
        try:
            body = self._post("/validate", self._session(api_key, api_secret))
            if not body.get("ok"):
                return {"ok": False, "detail": body.get("detail") or "MT5 login failed"}
            acct = body.get("account") or {}
            mode = str(acct.get("trade_mode") or "unknown").lower()
            label = (f"{acct.get('company') or self.profile_label} account "
                     f"{acct.get('login')} ({mode})")
            if is_paper and mode == "real":
                return {
                    "ok": False,
                    "detail": ("this is a REAL-money account - turn off Paper trading "
                               "mode to connect it"),
                }
            if not is_paper and mode != "real":
                return {"ok": True, "detail": f"{label} - orders will stay on {mode}"}
            return {"ok": True, "detail": label}
        except Exception as e:
            return self._net_unavailable(e)

    def health(self) -> dict[str, Any]:
        try:
            url, _headers = self._endpoint()
        except Exception as e:
            return {"ok": False, "reachable": False, "mt5_available": None,
                    "detail": str(e)[:200]}
        try:
            r = self.requests.get(f"{url}/health", timeout=5)
            try:
                body = r.json()
            except ValueError:
                body = {}
            reachable = r.status_code == 200 and body.get("status") == "ok"
            return {
                "ok": reachable and bool(body.get("mt5_available")),
                "reachable": reachable,
                "mt5_available": bool(body.get("mt5_available")),
                "detail": None if reachable else f"bridge HTTP {r.status_code}",
            }
        except Exception as e:
            return {"ok": False, "reachable": False, "mt5_available": None,
                    "detail": str(e)[:200]}

    def _account(self, api_key: str, api_secret: str, is_paper: bool) -> dict[str, Any]:
        body = self._post("/account", self._session(api_key, api_secret))
        if not body.get("ok"):
            raise RuntimeError(body.get("detail") or "MT5 account unavailable")
        acct = body.get("account") or {}
        equity = float(acct.get("equity") or 0)
        balance = float(acct.get("balance") or 0)
        return {
            "account_id": str(acct.get("login") or ""),
            "account_number": str(acct.get("login") or ""),
            "account_name": acct.get("name") or "",
            "server": acct.get("server"),
            "currency": acct.get("currency", "USD"),
            "environment": acct.get("trade_mode"),
            "balance": balance,
            "equity": equity,
            "unrealized_pl": round(equity - balance, 2),
            "margin_free": float(acct.get("margin_free") or 0),
            "leverage": acct.get("leverage"),
            "open_trade_count": int(acct.get("open_positions") or 0),
        }

    def size_order(self, api_key: str, api_secret: str, is_paper: bool, *,
                   symbol: str, side: str, stop_loss: float,
                   take_profit: float | None = None,
                   quantity_units: float | None = None,
                   risk_amount: float | None = None,
                   price: float | None = None) -> dict:
        """Ask the bridge for min-lot sizing, loss, and margin before ordering."""
        payload = {
            **self._session(api_key, api_secret),
            "symbol": self.normalize_symbol(symbol),
            "side": side.lower(),
            "stop_loss": float(stop_loss),
            "take_profit": take_profit,
            "quantity_units": quantity_units,
            "risk_amount": risk_amount,
            "price": price,
        }
        body = self._post("/size", payload)
        if not body.get("ok"):
            return {
                "ok": False,
                "feasible": False,
                "detail": body.get("detail") or f"{self.profile_label} bridge could not size the order",
            }
        return body

    def _place_order(self, api_key: str, api_secret: str, is_paper: bool, *,
                     symbol: str, side: str, quantity: float,
                     order_type: str, limit_price: float | None,
                     stop_loss: float | None = None,
                     take_profit: float | None = None) -> dict:
        payload = {
            **self._session(api_key, api_secret),
            "symbol": self.normalize_symbol(symbol),
            "side": side.lower(),
            "quantity_units": float(quantity),
            "order_type": order_type,
            "limit_price": limit_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "comment": "ORQEVA",
        }
        body = self._post("/order", payload)
        if not body.get("ok"):
            return {"ok": False,
                    "detail": body.get("detail") or f"{self.profile_label} bridge rejected the order"}
        return body

    def close_positions(self, api_key: str, api_secret: str, is_paper: bool, *,
                        symbol: str, side: str, quantity: float) -> dict:
        payload = {
            **self._session(api_key, api_secret),
            "symbol": self.normalize_symbol(symbol),
            "side": side.lower(),
            "quantity_units": float(quantity),
        }
        body = self._post("/close", payload)
        if not body.get("ok"):
            return {
                "ok": False,
                "detail": (body.get("detail")
                           or f"{self.profile_label} bridge could not close the position"),
            }
        return body


class GenericMT5Adapter(MT5Adapter):
    name = "mt5"
    display_name = "MT5 Broker"
