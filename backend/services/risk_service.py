from datetime import datetime, timezone

from backend.db.models import TRADES, RISK_SETTINGS, gen_uuid
from backend.db.supabase import SupabaseDB, now_iso, parse_dt
from backend.services import trade_service

# Cap aggregate notional at 80% of account value. Sizing and the gate share this
# constant so the auto-trader can never size a trade the gate then rejects.
MAX_TOTAL_EXPOSURE_PCT = 80.0
# Percentages are floats; 10.0% of a balance can land at 10.0000000001 and trip a
# strict ">" comparison. Allow a hair of tolerance on the cap comparisons.
_PCT_EPSILON = 1e-6


def remaining_exposure(status: dict) -> float:
    """Notional still available under the aggregate exposure cap."""
    account_value = float(status.get("account_value") or 0)
    limit = float(status.get("limits", {}).get("max_total_exposure_pct", MAX_TOTAL_EXPOSURE_PCT))
    return max(account_value * (limit / 100.0) - float(status.get("total_exposure") or 0), 0.0)


async def get_or_create_settings(db: SupabaseDB, user_id: str) -> dict:
    settings = await db.fetch_one(RISK_SETTINGS, {"user_id": user_id})
    if settings is None:
        settings = {
            "id": gen_uuid(),
            "user_id": user_id,
            "max_daily_loss_pct": 5.0,
            "max_positions": 10,
            "max_position_size_pct": 10.0,
            "max_daily_trades": 20,
            "kill_switch_active": False,
            "updated_at": now_iso(),
            "last_checked": None,
        }
        try:
            settings = await db.insert(RISK_SETTINGS, settings)
        except Exception:
            # Concurrent create raced; fall back to reading the winner.
            winner = await db.fetch_one(RISK_SETTINGS, {"user_id": user_id})
            if winner:
                settings = winner
    return settings


def _utc_day_start() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


async def get_risk_status(db: SupabaseDB, user_id: str, is_demo: bool | None = None,
                          account_value: float | None = None) -> dict:
    """User-level risk metrics computed from their trades + settings.

    ``is_demo`` scopes the metrics to one ledger: True = virtual/demo account,
    False = live account, None = both (legacy, unscoped). ``account_value``
    overrides the platform baseline with the venue's real equity for live
    routing, so size/exposure caps are measured against the actual account.
    """
    settings = await get_or_create_settings(db, user_id)

    base: dict = {"user_id": user_id}
    ledger: dict = {} if is_demo is None else {"is_demo": bool(is_demo)}

    closed = await db.fetch_all(
        TRADES, where={**base, "status": "closed", **ledger}, columns="id,pnl,closed_at"
    )
    realized = sum(float(r.get("pnl") or 0) for r in closed)
    if account_value is None:
        account_value = await trade_service.get_starting_balance(db, user_id, bool(is_demo)) + realized
    else:
        account_value = float(account_value)

    day_start = _utc_day_start()
    today_closed = [r for r in closed if parse_dt(r.get("closed_at")) and parse_dt(r["closed_at"]) >= day_start]
    daily_pnl = sum(float(r.get("pnl") or 0) for r in today_closed)

    opened_today = await db.fetch_all(
        TRADES,
        where={
            **base, **ledger,
            "opened_at": {"op": "gte", "value": day_start.isoformat().replace("+00:00", "Z")},
        },
        columns="id",
    )
    trades_today = len(opened_today)

    open_trades = await db.fetch_all(TRADES, where={**base, "status": "open", **ledger})
    exposure_by_market: dict[str, float] = {}
    for t in open_trades:
        mkt = t.get("market") or "other"
        exposure_by_market[mkt] = exposure_by_market.get(mkt, 0.0) + abs(float(t["quantity"]) * float(t["entry_price"]))
    total_exposure = sum(exposure_by_market.values())

    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in sorted(closed, key=lambda r: parse_dt(r.get("closed_at")) or datetime.min.replace(tzinfo=timezone.utc)):
        p = float(r.get("pnl") or 0)
        cum += p
        peak = max(peak, cum)
        max_dd = min(max_dd, cum - peak)

    max_daily_loss_usd = account_value * (float(settings.get("max_daily_loss_pct", 5)) / 100.0)
    daily_loss_used_pct = (
        min(abs(min(daily_pnl, 0.0)) / max_daily_loss_usd * 100.0, 999.0)
        if max_daily_loss_usd > 0 else 0.0
    )
    exposure_pct = total_exposure / account_value * 100.0 if account_value else 0.0
    max_daily_trades = int(settings.get("max_daily_trades") or 20)
    max_positions = int(settings.get("max_positions") or 10)
    trades_limit_used_pct = trades_today / max_daily_trades * 100.0 if max_daily_trades else 0.0

    score = "low"
    if (
        daily_loss_used_pct >= 80
        or exposure_pct > 60
        or len(open_trades) >= max_positions
        or trades_limit_used_pct >= 100
    ):
        score = "high"
    elif (
        daily_loss_used_pct >= 50
        or exposure_pct > 35
        or len(open_trades) >= max(max_positions - 2, 1)
        or trades_limit_used_pct >= 80
    ):
        score = "medium"

    return {
        "account_value": round(account_value, 2),
        "daily_pnl": round(daily_pnl, 2),
        "daily_loss_limit": round(max_daily_loss_usd, 2),
        "daily_loss_used_pct": round(daily_loss_used_pct, 1),
        "trades_today": trades_today,
        "max_daily_trades": max_daily_trades,
        "open_positions": len(open_trades),
        "max_positions": max_positions,
        "total_exposure": round(total_exposure, 2),
        "exposure_pct": round(exposure_pct, 1),
        "exposure_by_market": {k: round(v, 2) for k, v in sorted(exposure_by_market.items(), key=lambda kv: -kv[1])},
        "max_drawdown": round(max_dd, 2),
        "kill_switch_active": bool(settings.get("kill_switch_active")),
        "risk_score": score,
        "limits": {
            "max_daily_loss_pct": settings.get("max_daily_loss_pct", 5.0),
            "max_positions": max_positions,
            "max_position_size_pct": settings.get("max_position_size_pct", 10.0),
            "max_daily_trades": max_daily_trades,
            "max_total_exposure_pct": MAX_TOTAL_EXPOSURE_PCT,
        },
    }


async def pre_trade_check(db: SupabaseDB, user_id: str, market: str,
                          quantity: float, price: float,
                          status: dict | None = None,
                          is_demo: bool | None = None) -> tuple[bool, str]:
    """Gate for placing new orders. Returns (allowed, reason).

    ``price`` must be a resolved market price: the size and exposure caps below
    are proportional to ``quantity * price``, so a zero price silently passes.
    Callers that also need the status (e.g. to feed the central risk engine)
    can pass a pre-fetched one to avoid a second round of queries. ``is_demo``
    selects which ledger's balance the caps are measured against.
    """
    status = status or await get_risk_status(db, user_id, is_demo)

    if price is None or price <= 0:
        return False, "Price unavailable - cannot evaluate position size or exposure"

    if status["kill_switch_active"]:
        return False, "Kill switch is active - close positions or disable it first"

    if status["open_positions"] >= status["max_positions"]:
        return False, f"Max positions reached ({status['max_positions']})"

    if status["daily_loss_used_pct"] >= 100:
        return False, f"Daily loss limit hit (${status['daily_loss_limit']})"

    if status["trades_today"] >= status["max_daily_trades"]:
        return False, f"Daily trade limit reached ({status['max_daily_trades']} trades today)"

    # A negative/zero account value means capital is exhausted; dividing by it
    # would produce negative percentages that pass every "> limit" comparison.
    account_value = float(status["account_value"] or 0)
    if account_value <= 0:
        return False, "Account value is exhausted - close positions before trading again"

    notional = quantity * price
    max_position_pct = float(status["limits"]["max_position_size_pct"])
    pos_size_pct = notional / account_value * 100
    if pos_size_pct > max_position_pct + _PCT_EPSILON:
        return False, (
            f"Position size {pos_size_pct:.1f}% exceeds "
            f"{status['limits']['max_position_size_pct']}% limit"
        )

    max_exposure_pct = float(status["limits"].get("max_total_exposure_pct", MAX_TOTAL_EXPOSURE_PCT))
    projected_exposure_pct = (status["total_exposure"] + notional) / account_value * 100
    if projected_exposure_pct > max_exposure_pct + _PCT_EPSILON:
        return False, f"Total exposure would reach {projected_exposure_pct:.0f}% of account"

    return True, "OK"


def pre_trade_check_min_lot(status: dict, expected_loss: float, risk_cap: float,
                            margin_required: float | None = None,
                            margin_free: float | None = None,
                            broker_open_positions: int = 0) -> tuple[bool, str]:
    """Gate for the minimum-lot small-account mode.

    Notional/exposure percentages are meaningless when a $10 account must hold
    the broker's 0.01-lot minimum, so this gate deliberately checks only:
    kill switch, one-position-at-a-time, daily loss/trade limits, budgeted loss
    at the stop, and free margin from the broker.
    """
    if status.get("kill_switch_active"):
        return False, "Kill switch is active - close positions or disable it first"
    if (int(status.get("open_positions") or 0) >= 1
            or int(broker_open_positions or 0) >= 1):
        return False, "One open position at a time (min-lot mode)"
    if float(status.get("daily_loss_used_pct") or 0) >= 100:
        return False, f"Daily loss limit hit (${status.get('daily_loss_limit')})"
    max_daily_trades = int(status.get("max_daily_trades") or 20)
    if int(status.get("trades_today") or 0) >= max_daily_trades:
        return False, f"Daily trade limit reached ({max_daily_trades} trades today)"
    if float(status.get("account_value") or 0) <= 0:
        return False, "Account value is exhausted - close positions before trading again"
    if expected_loss is None or float(expected_loss) > float(risk_cap) + 1e-9:
        return False, (
            f"Loss at stop (${float(expected_loss or 0):.2f}) exceeds the "
            f"${float(risk_cap):.2f} small-account budget"
        )
    if margin_required is not None and margin_free is not None:
        if float(margin_required) > float(margin_free) * 0.9 + 1e-9:
            return False, (
                f"Free margin ${float(margin_free):.2f} cannot cover required "
                f"margin ${float(margin_required):.2f}"
            )
    return True, "OK"


async def update_limits(db: SupabaseDB, user_id: str,
                        max_daily_loss_pct: float | None = None,
                        max_positions: int | None = None,
                        max_position_size_pct: float | None = None,
                        max_daily_trades: int | None = None) -> dict:
    settings = await get_or_create_settings(db, user_id)
    changes: dict = {"updated_at": now_iso()}
    if max_daily_loss_pct is not None:
        changes["max_daily_loss_pct"] = max(0.1, min(max_daily_loss_pct, 50.0))
    if max_positions is not None:
        changes["max_positions"] = max(1, min(max_positions, 100))
    if max_position_size_pct is not None:
        changes["max_position_size_pct"] = max(0.5, min(max_position_size_pct, 100.0))
    if max_daily_trades is not None:
        changes["max_daily_trades"] = max(1, min(max_daily_trades, 200))
    updated = await db.update(RISK_SETTINGS, changes, where={"user_id": user_id})
    if updated:
        return updated[0]
    return settings


async def set_kill_switch(db: SupabaseDB, user_id: str, active: bool) -> dict:
    settings = await get_or_create_settings(db, user_id)
    updated = await db.update(RISK_SETTINGS, {"kill_switch_active": active, "updated_at": now_iso()}, where={"user_id": user_id})
    if updated:
        return updated[0]
    return settings