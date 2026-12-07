"""Scheduled broker account snapshots for the portfolio dashboard.

The bridge is only contacted when a snapshot is due, so a dashboard refresh never
blocks on the Windows VPS. Rows are append-only; the latest row per connection is
the current account summary and the older rows form the account equity curve.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from datetime import datetime, timezone

from backend.db.models import BROKER_ACCOUNT_SNAPSHOTS, EXCHANGE_CONNECTIONS, gen_uuid
from backend.db.supabase import SupabaseDB, now_iso, parse_dt
from backend.exchanges import get_adapter
from security.vault_provider import connection_secret_fields

log = logging.getLogger("account_snapshots")

_last_refresh: dict[str, float] = {}


def _env_float(name: str, default: float, minimum: float) -> float:
    try:
        return max(minimum, float(os.getenv(name, str(default))))
    except ValueError:
        return default


def refresh_interval() -> float:
    return _env_float("ACCOUNT_SNAPSHOT_INTERVAL_SECONDS", 300.0, 60.0)


def stale_after() -> float:
    return _env_float("ACCOUNT_SNAPSHOT_STALE_SECONDS", 1800.0, 60.0)


def _timeout() -> float:
    return _env_float("ACCOUNT_SNAPSHOT_TIMEOUT_SECONDS", 60.0, 5.0)


def _max_per_tick() -> int:
    try:
        return max(1, int(os.getenv("ACCOUNT_SNAPSHOT_MAX_PER_TICK", "5")))
    except ValueError:
        return 5


def reset_cache() -> None:
    _last_refresh.clear()


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _integer(value) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _snapshot_row(conn: dict, snapshot: dict) -> dict:
    equity = _number(snapshot.get("equity"))
    balance = _number(snapshot.get("balance"))
    unrealized = _number(snapshot.get("unrealized_pl"))
    if unrealized is None and equity is not None and balance is not None:
        unrealized = round(equity - balance, 2)
    account_id = snapshot.get("account_id") or snapshot.get("account_number")
    environment = snapshot.get("environment")
    return {
        "id": gen_uuid(),
        "user_id": conn.get("user_id"),
        "connection_id": conn.get("id"),
        "exchange": conn.get("exchange") or "broker",
        "account_id": str(account_id) if account_id not in (None, "") else None,
        "currency": snapshot.get("currency") or "USD",
        "environment": str(environment) if environment not in (None, "") else None,
        "is_paper": bool(conn.get("is_paper")),
        "balance": balance,
        "equity": equity,
        "unrealized_pl": unrealized,
        "margin_free": _number(snapshot.get("margin_free")),
        "leverage": _integer(snapshot.get("leverage")),
        "open_positions": _integer(
            snapshot.get("open_trade_count", snapshot.get("open_positions"))
        ),
        "captured_at": now_iso(),
    }


async def capture_connection(db: SupabaseDB, conn: dict) -> dict | None:
    """Read and persist one connection's account snapshot, or None on failure."""
    adapter = get_adapter(conn.get("exchange"))
    if adapter is None:
        return None
    try:
        api_key, api_secret = connection_secret_fields(conn)
    except Exception:
        log.debug("account snapshot: could not decrypt connection %s", conn.get("id"))
        return None

    def fetch() -> dict:
        return adapter.account(api_key, api_secret, conn.get("is_paper"))

    try:
        snapshot = await asyncio.wait_for(asyncio.to_thread(fetch), timeout=_timeout())
    except Exception as e:
        log.debug("account snapshot failed for %s: %s", conn.get("id"), str(e)[:160])
        return None
    if not isinstance(snapshot, dict):
        return None

    row = _snapshot_row(conn, snapshot)
    try:
        inserted = await db.insert(BROKER_ACCOUNT_SNAPSHOTS, row)
        return inserted or row
    except Exception:
        log.warning(
            "account snapshot insert failed - is the broker_account_snapshots migration applied?"
        )
        return None


async def refresh_all(
    db: SupabaseDB,
    *,
    user_id: str | None = None,
    force: bool = False,
    live_only: bool = True,
    max_connections: int | None = None,
) -> dict:
    """Capture due account snapshots. Never raises."""
    where = {"is_active": True}
    if user_id:
        where["user_id"] = user_id
    try:
        conns = await db.fetch_all(
            EXCHANGE_CONNECTIONS, where=where, order="connected_at.desc"
        )
    except Exception as e:
        return {"checked": 0, "captured": 0, "skipped": 0, "error": str(e)[:120]}

    if live_only:
        conns = [c for c in conns if not c.get("is_paper")]

    limit = max_connections or _max_per_tick()
    interval = refresh_interval()
    now = time.monotonic()
    checked = captured = 0
    for conn in conns:
        if checked >= limit:
            break
        key = str(conn.get("id") or "")
        last = _last_refresh.get(key)
        if not force and last is not None and now - last < interval:
            continue
        checked += 1
        row = await capture_connection(db, conn)
        _last_refresh[key] = time.monotonic()
        if row is not None:
            captured += 1
    return {
        "checked": checked,
        "captured": captured,
        "skipped": max(0, len(conns) - checked),
    }


def _is_stale(captured_at) -> bool:
    captured = parse_dt(captured_at)
    if not isinstance(captured, datetime):
        return True
    if captured.tzinfo is None:
        captured = captured.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - captured).total_seconds()
    return age > stale_after()


def _account_view(row: dict, tracked_pnl: float | None) -> dict:
    return {
        "connection_id": row.get("connection_id"),
        "exchange": row.get("exchange"),
        "account_id": row.get("account_id"),
        "currency": row.get("currency") or "USD",
        "environment": row.get("environment"),
        "is_paper": bool(row.get("is_paper")),
        "balance": _number(row.get("balance")),
        "equity": _number(row.get("equity")),
        "unrealized_pl": _number(row.get("unrealized_pl")),
        "margin_free": _number(row.get("margin_free")),
        "leverage": _integer(row.get("leverage")),
        "open_positions": _integer(row.get("open_positions")),
        "captured_at": row.get("captured_at"),
        "tracked_pnl": tracked_pnl,
        "is_stale": _is_stale(row.get("captured_at")),
    }


async def account_overview(db: SupabaseDB, user_id: str) -> dict:
    conns = await db.fetch_all(
        EXCHANGE_CONNECTIONS,
        where={"user_id": user_id, "is_active": True},
        order="connected_at.desc",
    )
    accounts: list[dict] = []
    for conn in conns:
        connection_id = conn.get("id")
        if not connection_id:
            continue
        latest = await db.fetch_all(
            BROKER_ACCOUNT_SNAPSHOTS,
            where={"user_id": user_id, "connection_id": connection_id},
            order="captured_at.desc",
            limit=1,
        )
        if not latest:
            continue
        row = latest[0]
        first = await db.fetch_all(
            BROKER_ACCOUNT_SNAPSHOTS,
            where={"user_id": user_id, "connection_id": connection_id},
            order="captured_at.asc",
            limit=1,
        )
        first_equity = _number(first[0].get("equity")) if first else None
        equity = _number(row.get("equity"))
        tracked = (
            round(equity - first_equity, 2)
            if equity is not None and first_equity is not None
            else None
        )
        accounts.append(_account_view(row, tracked))

    accounts.sort(key=lambda a: (a["is_paper"], a["exchange"] or "", a["account_id"] or ""))
    live = [a for a in accounts if not a["is_paper"]]
    currencies = {a["currency"] for a in live if a["currency"]}
    totals = {
        "accounts": len(live),
        "currency": next(iter(currencies)) if len(currencies) == 1 else ("MIXED" if currencies else "USD"),
        "equity": round(sum(a["equity"] or 0 for a in live), 2),
        "balance": round(sum(a["balance"] or 0 for a in live), 2),
        "unrealized_pl": round(sum(a["unrealized_pl"] or 0 for a in live), 2),
        "tracked_pnl": round(sum(a["tracked_pnl"] or 0 for a in live), 2),
        "open_positions": sum(a["open_positions"] or 0 for a in live),
    }
    return {"accounts": accounts, "totals": totals}


async def account_history(
    db: SupabaseDB, user_id: str, connection_id: str, limit: int = 200
) -> dict:
    rows = await db.fetch_all(
        BROKER_ACCOUNT_SNAPSHOTS,
        where={"user_id": user_id, "connection_id": connection_id},
        order="captured_at.desc",
        limit=limit,
    )
    points = [
        {
            "captured_at": row.get("captured_at"),
            "balance": _number(row.get("balance")),
            "equity": _number(row.get("equity")),
            "unrealized_pl": _number(row.get("unrealized_pl")),
        }
        for row in reversed(rows)
    ]
    return {"connection_id": connection_id, "points": points}
