from typing import Any

import requests

from backend.config import settings
from backend.exchanges.base import BaseAdapter

_TIMEOUT = 45


class IBKRAdapter(BaseAdapter):
    name = "ibkr"
    display_name = "Interactive Brokers"
    markets = ["stock"]
    needs_secret = False
    supports_order_routing = True
    supports_position_close = True

    key_label = "IBKR account"
    key_hint = "Operator-managed account id, e.g. DU1234567"
    secret_label = "Not used"
    needs_server = False

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        value = "".join(ch for ch in (symbol or "").strip().upper() if ch not in " /-")
        if not value:
            raise RuntimeError("symbol is required")
        return value

    @staticmethod
    def account_id(api_key: str) -> str:
        return (api_key or "").strip()

    def _endpoint(self) -> tuple[str, dict[str, str]]:
        url = (settings.IBKR_BRIDGE_URL or "").strip().rstrip("/")
        token = (settings.IBKR_BRIDGE_TOKEN or "").strip()
        if not url:
            raise RuntimeError("IBKR_BRIDGE_URL is not configured on the backend")
        if not token:
            raise RuntimeError("IBKR_BRIDGE_TOKEN is not configured on the backend")
        return url, {"X-Bridge-Token": token}

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url, headers = self._endpoint()
        r = requests.post(f"{url}{path}", json=payload, headers=headers, timeout=_TIMEOUT)
        try:
            body = r.json()
        except ValueError:
            raise RuntimeError(f"bridge HTTP {r.status_code}: {r.text[:120]}")
        if r.status_code >= 400:
            detail = body.get("detail") if isinstance(body, dict) else body
            raise RuntimeError(f"bridge HTTP {r.status_code}: {str(detail)[:150]}")
        return body

    def _session(self, api_key: str, is_paper: bool) -> dict[str, Any]:
        account = self.account_id(api_key) or (settings.IBKR_ACCOUNT_ID or "").strip()
        if not account:
            raise RuntimeError("IBKR account id is required")
        return {"account": account, "paper": bool(is_paper)}

    @staticmethod
    def _mode_matches(body: dict[str, Any], is_paper: bool) -> bool:
        account = str(body.get("account") or body.get("login") or "")
        if "paper" in body:
            paper = bool(body.get("paper"))
        elif "is_paper" in body:
            paper = bool(body.get("is_paper"))
        else:
            mode = str(body.get("trade_mode") or body.get("environment") or "").lower()
            paper = mode in ("paper", "demo", "simulated") or account.upper().startswith("DU")
        return paper == bool(is_paper)

    def _validate(self, api_key: str, api_secret: str, is_paper: bool) -> dict:
        try:
            body = self._post("/validate", self._session(api_key, is_paper))
            if not body.get("ok"):
                return {"ok": False, "detail": body.get("detail") or "IBKR login failed"}
            acct = body.get("account") or {}
            if not self._mode_matches(acct, is_paper):
                return {
                    "ok": False,
                    "detail": "paper mode does not match this IBKR account - change Paper trading mode",
                }
            label = f"{acct.get('account_id') or self.account_id(api_key)}"
            mode = "paper" if bool(is_paper) else "live"
            return {"ok": True, "detail": f"{label} ({mode}) - account reachable"}
        except Exception as e:
            return self._net_unavailable(e)

    def health(self) -> dict[str, Any]:
        try:
            url, _headers = self._endpoint()
        except Exception as e:
            return {"ok": False, "reachable": False, "mt5_available": None,
                    "detail": str(e)[:200]}
        try:
            r = requests.get(f"{url}/health", timeout=5)
            try:
                body = r.json()
            except ValueError:
                body = {}
            reachable = r.status_code == 200 and body.get("status") == "ok"
            return {
                "ok": reachable and bool(body.get("ibkr_available")),
                "reachable": reachable,
                "mt5_available": bool(body.get("ibkr_available")),
                "detail": None if reachable else f"bridge HTTP {r.status_code}",
            }
        except Exception as e:
            return {"ok": False, "reachable": False, "mt5_available": None,
                    "detail": str(e)[:200]}

    def _account(self, api_key: str, api_secret: str, is_paper: bool) -> dict[str, Any]:
        body = self._post("/account", self._session(api_key, is_paper))
        if not body.get("ok"):
            raise RuntimeError(body.get("detail") or "IBKR account unavailable")
        acct = body.get("account") or {}
        equity = float(acct.get("equity") or 0)
        balance = float(acct.get("balance") or 0)
        return {
            "account_id": str(acct.get("account_id") or self.account_id(api_key)),
            "account_number": str(acct.get("account_id") or self.account_id(api_key)),
            "server": acct.get("server") or "IBKR Gateway",
            "currency": acct.get("currency", "USD"),
            "environment": acct.get("trade_mode"),
            "balance": balance,
            "equity": equity,
            "unrealized_pl": round(equity - balance, 2),
            "margin_free": float(acct.get("margin_free") or 0),
            "leverage": acct.get("leverage"),
            "open_trade_count": int(acct.get("open_positions") or 0),
        }

    def _place_order(self, api_key: str, api_secret: str, is_paper: bool, *,
                     symbol: str, side: str, quantity: float,
                     order_type: str, limit_price: float | None,
                     stop_loss: float | None = None,
                     take_profit: float | None = None) -> dict:
        payload = {
            **self._session(api_key, is_paper),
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
            return {"ok": False, "detail": body.get("detail") or "IBKR bridge rejected the order"}
        return body

    def close_positions(self, api_key: str, api_secret: str, is_paper: bool, *,
                        symbol: str, side: str, quantity: float) -> dict:
        payload = {
            **self._session(api_key, is_paper),
            "symbol": self.normalize_symbol(symbol),
            "side": side.lower(),
            "quantity_units": float(quantity),
        }
        body = self._post("/close", payload)
        if not body.get("ok"):
            return {"ok": False,
                    "detail": body.get("detail") or "IBKR bridge could not close the position"}
        return body
