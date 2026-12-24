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


def failure_retry() -> float:
    return _env_float("ACCOUNT_SNAPSHOT_FAILURE_RETRY_SECONDS", 60.0, 5.0)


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


def _is_auth_failure(detail: str) -> bool:
    text = (detail or "").lower()
    return (
        "authorization failed" in text
        or "login failed" in text
        or "invalid account" in text
    )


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
        detail = str(e)[:300]
        log.warning("account snapshot failed for %s: %s", conn.get("id"), detail[:160])
        if _is_auth_failure(detail):
            # Wrong/expired broker password: stop hammering the shared MT5
            # terminal with failing logins (each one leaves it unauthorized
            # for every other account). Reconnecting reactivates it.
            try:
                await db.update(
                    EXCHANGE_CONNECTIONS,
                    {"is_active": False, "last_checked": now_iso()},
                    where={"id": conn.get("id")},
                )
                log.warning(
                    "deactivated connection %s after broker authorization failure - reconnect required",
                    conn.get("id"),
                )
            except Exception:
                pass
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
    retry = failure_retry()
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
        if row is not None:
            _last_refresh[key] = time.monotonic()
            captured += 1
        else:
            # A failed read is not "fresh": let it retry after a short backoff
            # instead of waiting the full success interval. Encoding the earlier
            # due-time as (now - interval + retry) makes the next attempt due in
            # `retry` seconds under the same `now - last < interval` check.
            _last_refresh[key] = time.monotonic() - interval + retry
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


async def _snapshot_extremes(
    db: SupabaseDB, user_id: str, connection_id: str
) -> tuple[list[dict], list[dict]]:
    """Latest and earliest snapshot for one connection, fetched concurrently."""
    where = {"user_id": user_id, "connection_id": connection_id}
    latest, first = await asyncio.gather(
        db.fetch_all(
            BROKER_ACCOUNT_SNAPSHOTS, where=where, order="captured_at.desc", limit=1
        ),
        db.fetch_all(
            BROKER_ACCOUNT_SNAPSHOTS, where=where, order="captured_at.asc", limit=1
        ),
    )
    return latest, first


async def account_overview(db: SupabaseDB, user_id: str) -> dict:
    conns = await db.fetch_all(
        EXCHANGE_CONNECTIONS,
        where={"user_id": user_id, "is_active": True},
        order="connected_at.desc",
    )
    targets = [c for c in conns if c.get("id")]
    # Fetch every connection's latest + first snapshot concurrently instead of two
    # serial round-trips each. Cap in-flight queries so many connections cannot
    # exhaust the Supabase client pool.
    gate = asyncio.Semaphore(8)

    async def load(conn: dict) -> tuple[list[dict], list[dict]]:
        async with gate:
            return await _snapshot_extremes(db, user_id, conn["id"])

    extremes = await asyncio.gather(*(load(c) for c in targets)) if targets else []

    accounts: list[dict] = []
    for _conn, (latest, first) in zip(targets, extremes):
        if not latest:
            continue
        row = latest[0]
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
