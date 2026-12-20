import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.db.database import get_db
from backend.db.models import AUTO_TRADE_LOG, EXCHANGE_CONNECTIONS, SIGNALS
from backend.db.supabase import SupabaseDB
from backend.db.schemas import AutoTradeSettings, AutoTradeLogResponse
from backend.auth import get_current_user
from backend.middleware.rate_limiter import check_rate_limit
from backend.services import auto_trade_service
from backend.services import order_executor

router = APIRouter(prefix="/api/auto-trade", tags=["auto-trade"])


@router.get("/settings")
async def get_settings(
    db: SupabaseDB = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    check_rate_limit(user["id"], user.get("tier", "free"))
    settings = await auto_trade_service.get_or_create_settings(db, user["id"])
    return auto_trade_service._view_settings(settings)


@router.put("/settings", response_model=AutoTradeSettings)
async def put_settings(
    body: AutoTradeSettings,
    db: SupabaseDB = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    check_rate_limit(user["id"], user.get("tier", "free"))
    if (body.route == "live"
            and auto_trade_service._TIER_RANK.get(user.get("tier") or "free", 0)
            < auto_trade_service._LIVE_MIN_TIER_RANK):
        raise HTTPException(
            status_code=403,
            detail="Live routing requires a paid plan - upgrade to unlock real-money auto-trade",
        )
    updated = await auto_trade_service.update_settings(db, user["id"], body)
    return auto_trade_service._view_settings(updated)


@router.get("/log")
async def get_log(
    limit: int = Query(50, ge=1, le=200),
    db: SupabaseDB = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    check_rate_limit(user["id"], user.get("tier", "free"))
    rows = await db.fetch_all(
        AUTO_TRADE_LOG,
        where={"user_id": user["id"]},
        order="created_at.desc",
        limit=limit,
    )
    return {"entries": [AutoTradeLogResponse(**row).model_dump() for row in rows]} if rows else {"entries": []}


@router.get("/readiness")
async def get_readiness(
    symbol: str = Query("EUR/USD", min_length=3, max_length=24),
    side: str = Query("buy", pattern="^(buy|sell)$"),
    stop_pips: float = Query(50.0, gt=0, le=10000),
    db: SupabaseDB = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    """Read-only preview of min-lot sizing on each connected MT5 account.

    Uses the user's ``min_lot_risk_pct`` cap and a representative stop distance
    to show whether the broker's minimum lot fits, without placing any order.
    """
    check_rate_limit(user["id"], user.get("tier", "free"))
    settings = await auto_trade_service.get_or_create_settings(db, user["id"])
    view = auto_trade_service._view_settings(settings)
    risk_pct = float(view.get("min_lot_risk_pct") or 50.0)
    conns = await db.fetch_all(
        EXCHANGE_CONNECTIONS,
        where={"user_id": user["id"], "is_active": True},
        order="connected_at.desc",
    )
    market = "commodity" if symbol.upper().startswith(("XAU", "XAG", "BRENT", "WTI", "NATGAS", "GOLD", "SILVER")) else "forex"
    price = await order_executor.live_price(market, symbol)
    if not price or price <= 0:
        rows = await db.fetch_all(
            SIGNALS, where={"market": market, "symbol": symbol},
            order="created_at.desc", limit=1,
        )
        price = float(rows[0].get("entry_price") or 0) if rows else None

    results = []
    for conn in conns:
        adapter = order_executor.get_adapter(conn.get("exchange"))
        if not adapter or not getattr(adapter, "needs_server", False):
            continue
        item: dict = {
            "connection_id": conn.get("id"),
            "exchange": conn.get("exchange"),
            "is_paper": bool(conn.get("is_paper")),
            "symbol": symbol.upper(),
            "side": side,
            "stop_pips": stop_pips,
        }
        if not price or price <= 0:
            item.update({"feasible": False, "reason": "price unavailable for preview"})
            results.append(item)
            continue
        snapshot = await order_executor.broker_account_snapshot(conn, ttl=0)
        equity = float((snapshot or {}).get("equity") or 0)
        if equity <= 0:
            item.update({"feasible": False, "reason": "could not read account equity"})
            results.append(item)
            continue
        if "JPY" in symbol.upper():
            pip = 0.01
        elif market == "commodity":
            pip = 0.1
        else:
            pip = 0.0001
        distance = float(stop_pips) * pip
        stop = float(price) - distance if side == "buy" else float(price) + distance
        target = float(price) + distance * 2 if side == "buy" else float(price) - distance * 2
        risk_cap = equity * risk_pct / 100.0
        item.update({
            "equity": round(equity, 2),
            "currency": (snapshot or {}).get("currency") or "USD",
            "risk_pct": risk_pct,
            "risk_cap": round(risk_cap, 2),
            "entry_price": float(price),
            "preview_stop": round(stop, 5),
        })
        size_fn = getattr(adapter, "size_order", None)
        if not callable(size_fn):
            item.update({
                "feasible": False,
                "reason": "bridge /size unavailable - update the MT5 bridge on the VPS",
            })
            results.append(item)
            continue
        try:
            api_key, api_secret = order_executor.creds(conn)
        except Exception as e:
            item.update({
                "feasible": False,
                "reason": f"credentials unavailable: {str(e)[:120]}",
            })
            results.append(item)
            continue
        try:
            sized = await asyncio.to_thread(
                size_fn, api_key, api_secret, conn.get("is_paper"),
                symbol=symbol, side=side, stop_loss=float(stop),
                take_profit=float(target), risk_amount=risk_cap,
                price=float(price),
            )
        except Exception as e:
            item.update({"feasible": False, "reason": str(e)[:200]})
            results.append(item)
            continue
        if not sized.get("ok"):
            item.update({
                "feasible": False,
                "reason": sized.get("detail") or "bridge sizing failed",
            })
            results.append(item)
            continue
        item.update({
            "feasible": bool(sized.get("feasible")),
            "reason": sized.get("reason") or sized.get("detail"),
            "lots": sized.get("lots"),
            "units": sized.get("units"),
            "min_units": sized.get("min_units"),
            "stop_loss": sized.get("stop_loss"),
            "take_profit": sized.get("take_profit"),
            "expected_loss": sized.get("expected_loss"),
            "margin_required": sized.get("margin_required"),
            "margin_free": sized.get("margin_free"),
            "leverage": sized.get("leverage"),
        })
        results.append(item)

    return {
        "symbol": symbol.upper(),
        "side": side,
        "stop_pips": stop_pips,
        "min_lot_risk_pct": risk_pct,
        "per_trade_risk_pct": view.get("per_trade_risk_pct"),
        "connections": results,
    }