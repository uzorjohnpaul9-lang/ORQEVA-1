import hmac
import logging
import os
import threading
import time
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

try:
    from ibapi.client import EClient
    from ibapi.contract import Contract
    from ibapi.order import Order
    from ibapi.wrapper import EWrapper
except Exception:
    EClient = None
    Contract = None
    Order = None
    EWrapper = None

    class EClient:
        def __init__(self, wrapper):
            pass

    class EWrapper:
        pass

log = logging.getLogger("orqeva.ibkr")

app = FastAPI(title="ORQEVA IBKR Bridge", version="1.0.0")

_CONNECT_TIMEOUT = float(os.getenv("IBKR_CONNECT_TIMEOUT", "10"))
_DATA_TIMEOUT = float(os.getenv("IBKR_DATA_TIMEOUT", "10"))
_SUMMARY_REQ_ID = 9001
_POSITIONS_REQ_ID = 9002

_GLOBAL_EXCHANGES = {
    "GB": ("LSE", "GBP"), "L": ("LSE", "GBP"),
    "JP": ("TSEJPY", "JPY"), "T": ("TSEJPY", "JPY"),
    "DE": ("IBIS", "EUR"), "F": ("IBIS", "EUR"),
    "FR": ("SBF", "EUR"), "PA": ("SBF", "EUR"),
    "NL": ("AEB", "EUR"), "AS": ("AEB", "EUR"),
    "CH": ("SWX", "CHF"), "SW": ("SWX", "CHF"), "S": ("SWX", "CHF"),
    "IT": ("BORS ITALIANA", "EUR"), "MI": ("BORS ITALIANA", "EUR"),
    "ES": ("BME", "EUR"), "MC": ("BME", "EUR"),
    "HK": ("SEHK", "HKD"),
    "AU": ("ASX", "AUD"), "AX": ("ASX", "AUD"),
    "CA": ("SMART", "CAD"), "TO": ("SMART", "CAD"), "V": ("SMART", "CAD"),
    "KS": ("KRX", "KRW"), "TW": ("TSE", "TWD"), "NS": ("NSE", "INR"),
}


class BridgeError(RuntimeError):
    pass


def normalize_symbol(symbol: str) -> str:
    return "".join(ch for ch in (symbol or "").strip().upper() if ch not in " /-")


def symbol_spec(symbol: str) -> tuple[str, str, str]:
    value = normalize_symbol(symbol).replace(":", ".")
    if not value:
        raise BridgeError("symbol is required")
    if "." in value:
        base, suffix = value.rsplit(".", 1)
        if base and suffix in _GLOBAL_EXCHANGES:
            exchange, currency = _GLOBAL_EXCHANGES[suffix]
            return base, exchange, currency
    return value, "SMART", "USD"


def _bool_env(name: str) -> bool | None:
    value = os.getenv(name, "").strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return None


def allowed_accounts() -> list[str]:
    raw = os.getenv("IBKR_ALLOWED_ACCOUNTS") or os.getenv("IBKR_ACCOUNT_ID") or ""
    return [item.strip() for item in raw.split(",") if item.strip()]


def resolve_account(requested: str) -> str:
    allowed = allowed_accounts()
    account = (requested or "").strip()
    if allowed and account and account not in allowed:
        raise BridgeError("IBKR account is not permitted on this bridge")
    account = account or (allowed[0] if allowed else "")
    if not account:
        raise BridgeError("IBKR account is required")
    return account


def is_paper_account(account: str, summary: dict[str, str]) -> bool:
    configured = _bool_env("IBKR_PAPER_MODE")
    if configured is not None:
        return configured
    mode = str(summary.get("AccountType") or "").upper()
    if mode in ("PAPER", "DEMO", "SIMULATED"):
        return True
    upper = account.upper()
    return upper.startswith("DU") or "PAPER" in upper


class IBKRClient(EWrapper, EClient):
    def __init__(self) -> None:
        EWrapper.__init__(self)
        EClient.__init__(self, self)
        self.connected_event = threading.Event()
        self.next_order_id_event = threading.Event()
        self.account_summary_event = threading.Event()
        self.positions_event = threading.Event()
        self.next_order_id: int | None = None
        self._next_request_id = 9100
        self._id_lock = threading.Lock()
        self.account_values: dict[str, dict[str, str]] = {}
        self.contract_events: dict[int, threading.Event] = {}
        self.contract_results: dict[int, list[Any]] = {}
        self.positions: list[dict[str, Any]] = []
        self.order_status: dict[int, str] = {}
        self.errors: list[str] = []

    def connectAck(self) -> None:
        self.connected_event.set()

    def connectionClosed(self) -> None:
        self.connected_event.clear()

    def nextValidId(self, orderId: int) -> None:
        self.next_order_id = int(orderId)
        self.next_order_id_event.set()

    def accountSummary(self, reqId: int, account: str, tag: str,
                       value: str, currency: str) -> None:
        self.account_values.setdefault(account, {})[tag] = value

    def accountSummaryEnd(self, reqId: int) -> None:
        self.account_summary_event.set()

    def contractDetails(self, reqId: int, contractDetails: Any) -> None:
        self.contract_results.setdefault(reqId, []).append(contractDetails.contract)

    def contractDetailsEnd(self, reqId: int) -> None:
        event = self.contract_events.get(reqId)
        if event:
            event.set()

    def position(self, account: str, contract: Any, pos: Decimal,
                 avgCost: float) -> None:
        self.positions.append({
            "account": account,
            "symbol": getattr(contract, "symbol", ""),
            "conId": int(getattr(contract, "conId", 0) or 0),
            "position": float(pos or 0),
            "average_cost": float(avgCost or 0),
        })

    def positionEnd(self) -> None:
        self.positions_event.set()

    def orderStatus(self, orderId: int, status: str, filled: Decimal,
                    remaining: Decimal, avgFillPrice: float, permId: int,
                    parentId: int, lastFillPrice: float, clientId: int,
                    whyHeld: str, mktCapPrice: float = 0.0) -> None:
        self.order_status[int(orderId)] = status

    def error(self, reqId: int, errorCode: int, errorMsg: str, *args: Any) -> None:
        if errorCode in (2104, 2106, 2158):
            return
        message = f"IBKR error [{errorCode}]: {errorMsg}"
        self.errors.append(message[:200])
        event = self.contract_events.get(reqId)
        if event:
            event.set()
        log.warning(message)

    def new_request_id(self) -> int:
        with self._id_lock:
            self._next_request_id += 1
            return self._next_request_id

    def get_order_id(self) -> int:
        if self.next_order_id is None:
            raise BridgeError("IBKR did not provide a next valid order id")
        order_id = self.next_order_id
        self.next_order_id += 1
        return order_id


def _load_ibapi() -> None:
    if EClient is None or EWrapper is None or Contract is None or Order is None:
        raise BridgeError(
            "ibapi is not installed - install bridge/requirements.txt on the Windows host"
        )


@contextmanager
def ibkr_session(account: str):
    _load_ibapi()
    host = os.getenv("IBKR_HOST", "127.0.0.1")
    port = int(os.getenv("IBKR_PORT", "7492"))
    client_id = int(os.getenv("IBKR_CLIENT_ID", "12"))
    client = IBKRClient()
    client.connect(host, port, client_id)
    thread = threading.Thread(target=client.run, daemon=True)
    thread.start()
    try:
        client.reqIds(-1)
        deadline = time.monotonic() + _CONNECT_TIMEOUT
        while not client.connected_event.is_set() and not client.next_order_id_event.is_set():
            if time.monotonic() > deadline:
                raise BridgeError("could not connect to IBKR Gateway/TWS")
            time.sleep(0.05)
        if not client.next_order_id_event.wait(_CONNECT_TIMEOUT):
            raise BridgeError("IBKR did not return a next valid order id")
        client.reqAccountSummary(_SUMMARY_REQ_ID, "All",
                                 "AccountType,NetLiquidation,TotalCashValue,"
                                 "AvailableFunds,EquityWithLoanValue")
        client.account_summary_event.wait(_DATA_TIMEOUT)
        client.reqPositions()
        client.positions_event.wait(_DATA_TIMEOUT)
        yield client
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
        thread.join(timeout=3)


def account_summary(client: IBKRClient, account: str) -> dict[str, str]:
    return dict(client.account_values.get(account) or client.account_values.get("") or {})


def account_payload(client: IBKRClient, account: str) -> dict[str, Any]:
    summary = account_summary(client, account)
    equity = float(summary.get("NetLiquidation") or summary.get("EquityWithLoanValue") or 0)
    balance = float(summary.get("TotalCashValue") or equity)
    positions = sum(
        1 for p in client.positions
        if not account or p.get("account") in (account, "")
    )
    paper = is_paper_account(account, summary)
    return {
        "account_id": account,
        "login": account,
        "server": os.getenv("IBKR_HOST", "127.0.0.1"),
        "company": "Interactive Brokers",
        "currency": summary.get("Currency") or "USD",
        "balance": balance,
        "equity": equity,
        "margin_free": float(summary.get("AvailableFunds") or 0),
        "leverage": None,
        "trade_mode": "paper" if paper else "live",
        "paper": paper,
        "account_type": summary.get("AccountType") or "",
        "open_positions": positions,
    }


def enforce_paper_mode(requested: bool | None, account: dict[str, Any]) -> None:
    if requested is None:
        return
    if bool(account.get("paper")) != bool(requested):
        raise BridgeError(
            "paper mode does not match this IBKR account - change Paper trading mode"
        )


def resolve_contract(client: IBKRClient, symbol: str) -> Any:
    base, exchange, currency = symbol_spec(symbol)
    attempts = [(base, exchange, currency)]
    if exchange != "SMART" or currency != "USD":
        attempts.append((normalize_symbol(symbol), "SMART", "USD"))
    errors: list[str] = []
    for attempted, attempted_exchange, attempted_currency in attempts:
        contract = Contract()
        contract.symbol = attempted
        contract.secType = "STK"
        contract.exchange = attempted_exchange
        contract.currency = attempted_currency
        req_id = client.new_request_id()
        event = threading.Event()
        client.contract_events[req_id] = event
        client.contract_results[req_id] = []
        client.reqContractDetails(req_id, contract)
        event.wait(_DATA_TIMEOUT)
        results = client.contract_results.get(req_id) or []
        if results:
            return results[0]
        errors.append(f"{attempted}@{attempted_exchange}")
    detail = errors[-1] if errors else symbol
    raise BridgeError(f"symbol {detail} is not available on this IBKR account")


def make_order(action: str, quantity: float, *, transmit: bool,
               parent_id: int | None = None, order_type: str = "MKT",
               limit_price: float | None = None, stop_price: float | None = None,
               comment: str = "ORQEVA") -> Any:
    order = Order()
    order.action = action
    order.orderType = order_type
    order.totalQuantity = Decimal(str(quantity))
    order.tif = "DAY"
    order.transmit = transmit
    order.orderRef = (comment or "ORQEVA")[:18]
    if parent_id is not None:
        order.parentId = int(parent_id)
    if limit_price is not None:
        order.lmtPrice = float(limit_price)
    if stop_price is not None:
        order.auxPrice = float(stop_price)
    return order


def protective_kind(stop_loss: float | None, take_profit: float | None) -> str:
    if stop_loss and take_profit:
        return "bracket"
    if stop_loss:
        return "stop_loss"
    if take_profit:
        return "take_profit"
    return "none"


def send_order(client: IBKRClient, body: "OrderBody", account: dict[str, Any]) -> dict[str, Any]:
    enforce_paper_mode(body.paper, account)
    contract = resolve_contract(client, body.symbol)
    quantity = float(body.quantity_units)
    if quantity <= 0:
        raise BridgeError("quantity must be positive")
    if body.order_type == "limit" and not body.limit_price:
        raise BridgeError("limit orders require limit_price")

    parent_id = client.get_order_id()
    action = "BUY" if body.side == "buy" else "SELL"
    protective = protective_kind(body.stop_loss, body.take_profit)
    parent = make_order(
        action, quantity, transmit=protective == "none",
        order_type="LMT" if body.order_type == "limit" else "MKT",
        limit_price=body.limit_price, comment=body.comment,
    )
    client.placeOrder(parent_id, contract, parent)

    if body.take_profit:
        child_id = client.get_order_id()
        child = make_order(
            "SELL" if action == "BUY" else "BUY", quantity,
            transmit=not bool(body.stop_loss), parent_id=parent_id,
            order_type="LMT", limit_price=body.take_profit, comment=body.comment,
        )
        client.placeOrder(child_id, contract, child)
    if body.stop_loss:
        child_id = client.get_order_id()
        child = make_order(
            "SELL" if action == "BUY" else "BUY", quantity,
            transmit=True, parent_id=parent_id,
            order_type="STP", stop_price=body.stop_loss, comment=body.comment,
        )
        client.placeOrder(child_id, contract, child)

    return {
        "ok": True,
        "broker_order_id": str(parent_id),
        "broker_status": "SUBMITTED",
        "filled_price": None,
        "protective": protective,
        "detail": "order acknowledged by IBKR",
        "symbol": getattr(contract, "symbol", body.symbol),
        "account": account.get("account_id"),
    }


def close_position(client: IBKRClient, body: "CloseBody", account: dict[str, Any]) -> dict[str, Any]:
    enforce_paper_mode(body.paper, account)
    contract = resolve_contract(client, body.symbol)
    wanted = float(body.quantity_units)
    con_id = int(getattr(contract, "conId", 0) or 0)
    matches = [
        p for p in client.positions
        if (not account.get("account_id") or p.get("account") in (account["account_id"], ""))
        and (p.get("conId") == con_id or p.get("symbol") == getattr(contract, "symbol", ""))
        and float(p.get("position") or 0) != 0
    ]
    if not matches:
        raise BridgeError(f"no open ORQEVA position on {body.symbol} to close - close it manually in IBKR")
    position = matches[0]
    signed = float(position.get("position") or 0)
    quantity = min(abs(signed), wanted)
    if quantity <= 0:
        raise BridgeError("quantity must be positive")
    order_id = client.get_order_id()
    order = make_order("SELL" if signed > 0 else "BUY", quantity, transmit=True,
                       comment="ORQEVA close")
    client.placeOrder(order_id, contract, order)
    return {
        "ok": True,
        "broker_order_id": str(order_id),
        "broker_status": "SUBMITTED",
        "filled_price": None,
        "close_price": None,
        "protective": "none",
        "closed_volume_units": quantity,
        "closed_quantity": quantity,
        "tickets": [str(order_id)],
        "detail": f"close acknowledged for {quantity:g} shares",
    }


class Credentials(BaseModel):
    account: str | None = Field(default=None, max_length=64)
    paper: bool | None = None

    def resolved_account(self) -> str:
        return (self.account or os.getenv("IBKR_ACCOUNT_ID", "") or "").strip()


class OrderBody(Credentials):
    symbol: str = Field(..., min_length=1, max_length=32)
    side: str = Field(..., pattern="^(buy|sell)$")
    quantity_units: float = Field(..., gt=0)
    order_type: str = Field(default="market", pattern="^(market|limit)$")
    limit_price: float | None = Field(default=None, gt=0)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)
    comment: str = Field(default="ORQEVA", max_length=18)


class CloseBody(Credentials):
    symbol: str = Field(..., min_length=1, max_length=32)
    side: str = Field(..., pattern="^(buy|sell)$")
    quantity_units: float = Field(..., gt=0)


def require_token(x_bridge_token: str | None = Header(default=None)) -> None:
    expected = os.getenv("IBKR_BRIDGE_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503,
                            detail="IBKR_BRIDGE_TOKEN is not configured on the bridge")
    if not x_bridge_token or not hmac.compare_digest(x_bridge_token, expected):
        raise HTTPException(status_code=401, detail="invalid bridge token")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "ibkr_available": EClient is not None,
            "connected": False}


@app.post("/validate", dependencies=[Depends(require_token)])
def validate(body: Credentials) -> dict[str, Any]:
    try:
        account = resolve_account(body.resolved_account())
        with ibkr_session(account) as client:
            snapshot = account_payload(client, account)
            enforce_paper_mode(body.paper, snapshot)
        return {"ok": True, "detail": "account reachable", "account": snapshot}
    except BridgeError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:
        return {"ok": False, "detail": f"bridge error: {str(e)[:200]}"}


@app.post("/account", dependencies=[Depends(require_token)])
def account(body: Credentials) -> dict[str, Any]:
    try:
        account_id = resolve_account(body.resolved_account())
        with ibkr_session(account_id) as client:
            snapshot = account_payload(client, account_id)
            enforce_paper_mode(body.paper, snapshot)
        return {"ok": True, "account": snapshot}
    except BridgeError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:
        return {"ok": False, "detail": f"bridge error: {str(e)[:200]}"}


@app.post("/order", dependencies=[Depends(require_token)])
def order(body: OrderBody) -> dict[str, Any]:
    try:
        account_id = resolve_account(body.resolved_account())
        with ibkr_session(account_id) as client:
            return send_order(client, body, account_payload(client, account_id))
    except BridgeError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:
        return {"ok": False, "detail": f"bridge error: {str(e)[:200]}"}


@app.post("/close", dependencies=[Depends(require_token)])
def close(body: CloseBody) -> dict[str, Any]:
    try:
        account_id = resolve_account(body.resolved_account())
        with ibkr_session(account_id) as client:
            return close_position(client, body, account_payload(client, account_id))
    except BridgeError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:
        return {"ok": False, "detail": f"bridge error: {str(e)[:200]}"}
