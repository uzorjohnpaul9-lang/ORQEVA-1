"""AI Auto-Trade (Phase 16): the engine's signals auto-place orders for opted-in users.

Runs inside :func:`backend.services.engine_service.run_scan` after signals are saved,
so it fires both on the 15-minute schedule and on an admin-triggered scan. Every attempt
is written to :ref:`auto_trade_log` (UNIQUE(user_id, signal_id) keeps re-scans harmless).

Flow per signal x user: tier gate -> market enabled -> confidence -> dedupe ->
route (live uses only live connections, paper uses paper connections or the
simulated ledger - never a silent fallback from live to paper) ->
user risk pre-check -> central engine gate -> risk-per-trade sizing -> place -> ledger.
"""
import asyncio
import json
import logging
import math
import os

from backend.db.models import (
    USERS,
    AUTO_TRADE_LOG,
    AUTO_TRADE_SETTINGS,
    gen_uuid,
)
from backend.db.supabase import SupabaseDB, now_iso
from backend.db.schemas import AutoTradeSettings
from backend.services import notification_service as notif_service
from backend.services import risk_service, signal_terms
from backend.services import telegram_service
from backend.services import order_executor
from backend.services.order_executor import (
    active_connection,
    broker_account_snapshot,
    broker_account_value,
    is_demo_ledger,
    live_price,
    place_and_record,
)
from backend.api.risk import central

log = logging.getLogger("auto_trade")

# Market -> minimum tier that may auto-trade (mirrors engine_service._ENGINE_SPECS).
_MARKET_MIN_TIER = {"stock": "premium", "forex": "free", "crypto": "vip", "commodity": "premium"}
_TIER_RANK = {"free": 0, "premium": 1, "vip": 2}

# Live routing is a paid entitlement; free users auto-trade the paper ledger only.
_LIVE_MIN_TIER_RANK = 1

MARKETS = ["stock", "forex", "crypto", "commodity"]


def _as_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return parsed
        return [part.strip() for part in value.split(",") if part.strip()]
    return []


def _symbol_key(symbol: str | None) -> str:
    return "".join(ch for ch in (symbol or "").upper() if ch not in "/- ")


def normalize_symbols(values) -> list[str]:
    """Canonical, de-duplicated allowlist entries (uppercase tickers)."""
    out: list[str] = []
    seen: set[str] = set()
    for value in _as_list(values):
        symbol = str(value or "").strip().upper()
        key = _symbol_key(symbol)
        if not symbol or not key or key in seen:
            continue
        seen.add(key)
        out.append(symbol)
        if len(out) >= 200:
            break
    return out


def symbol_allowed(signal_symbol: str | None, allowed: list[str]) -> bool:
    """True when the allowlist is empty or contains the signal's symbol."""
    allowed_keys = {_symbol_key(s) for s in allowed}
    if not allowed_keys:
        return True
    return _symbol_key(signal_symbol) in allowed_keys

# The ledger must show every signal the engine evaluated, so there is no
# reason-based throttle: a distinct signal is always a distinct row. Repeated
# attempts for the same (user, signal) are already stopped by the `existing`
# dedupe check and the UNIQUE(user_id, signal_id) constraint.


async def get_or_create_settings(db: SupabaseDB, user_id: str) -> dict:
    settings = await db.fetch_one(AUTO_TRADE_SETTINGS, {"user_id": user_id})
    if settings is not None:
        return settings
    defaults = AutoTradeSettings().model_dump()
    try:
        row = {
            "id": gen_uuid(),
            "user_id": user_id,
            "enabled": defaults["enabled"],
            "route": defaults["route"],
            "markets": defaults["markets"],
            "per_trade_risk_pct": defaults["per_trade_risk_pct"],
            "min_lot_risk_pct": defaults["min_lot_risk_pct"],
            "min_confidence": defaults["min_confidence"],
            "terms": defaults["terms"],
            "symbols": defaults["symbols"],
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        attempts = [
            row,
            {k: v for k, v in row.items() if k != "min_lot_risk_pct"},
            {k: v for k, v in row.items()
             if k not in ("min_lot_risk_pct", "symbols")},
            {k: v for k, v in row.items()
             if k not in ("min_lot_risk_pct", "terms")},
            {k: v for k, v in row.items()
             if k not in ("min_lot_risk_pct", "symbols", "terms")},
            {k: v for k, v in row.items() if k != "symbols"},
            {k: v for k, v in row.items() if k != "terms"},
            {k: v for k, v in row.items() if k not in ("symbols", "terms")},
        ]
        for attempt in attempts:
            try:
                return await db.insert(AUTO_TRADE_SETTINGS, attempt)
            except Exception:
                continue
        winner = await db.fetch_one(AUTO_TRADE_SETTINGS, {"user_id": user_id})
        if winner:
            return winner
        return {**defaults, "user_id": user_id}
    except Exception:
        winner = await db.fetch_one(AUTO_TRADE_SETTINGS, {"user_id": user_id})
        if winner:
            return winner
        return {**defaults, "user_id": user_id}


async def update_settings(db: SupabaseDB, user_id: str, data: AutoTradeSettings) -> dict:
    current = await get_or_create_settings(db, user_id)
    markets = [m for m in data.markets if m in MARKETS] or MARKETS
    terms = signal_terms.normalize_terms(data.terms)
    changes = {
        "enabled": data.enabled,
        "route": data.route,
        "markets": markets,
        "per_trade_risk_pct": data.per_trade_risk_pct,
        "min_lot_risk_pct": data.min_lot_risk_pct,
        "min_confidence": data.min_confidence,
        "terms": terms,
        "symbols": normalize_symbols(data.symbols),
        "updated_at": now_iso(),
    }
    attempts = [
        changes,
        {k: v for k, v in changes.items() if k != "min_lot_risk_pct"},
        {k: v for k, v in changes.items()
         if k not in ("min_lot_risk_pct", "symbols")},
        {k: v for k, v in changes.items()
         if k not in ("min_lot_risk_pct", "terms")},
        {k: v for k, v in changes.items()
         if k not in ("min_lot_risk_pct", "symbols", "terms")},
        {k: v for k, v in changes.items() if k != "symbols"},
        {k: v for k, v in changes.items() if k != "terms"},
        {k: v for k, v in changes.items() if k not in ("symbols", "terms")},
    ]
    for attempt in attempts:
        try:
            updated = await db.update(AUTO_TRADE_SETTINGS, attempt, where={"user_id": user_id})
            if updated:
                return updated[0]
        except Exception:
            continue
    return {**current, **changes}


def _view_settings(s: dict) -> dict:
    markets = _as_list(s.get("markets")) or MARKETS
    return {
        "enabled": bool(s.get("enabled")),
        "route": s.get("route") or "paper",
        "markets": [m for m in markets if m in MARKETS],
        "per_trade_risk_pct": float(s["per_trade_risk_pct"]) if s.get("per_trade_risk_pct") is not None else 1.0,
        "min_lot_risk_pct": float(s["min_lot_risk_pct"]) if s.get("min_lot_risk_pct") is not None else 50.0,
        "min_confidence": float(s["min_confidence"]) if s.get("min_confidence") is not None else 0.0,
        "terms": signal_terms.normalize_terms(s.get("terms")),
        "symbols": normalize_symbols(s.get("symbols")),
        "updated_at": s.get("updated_at"),
    }


def _tier_allows(tier: str | None, market: str) -> bool:
    if market not in _MARKET_MIN_TIER:
        return False
    return _TIER_RANK.get(tier or "free", 0) >= _TIER_RANK[_MARKET_MIN_TIER[market]]


def _size_trade(signal: dict, account_value: float, risk_pct: float, max_pos_pct: float,
                price: float | None = None,
                remaining_exposure: float | None = None) -> float | None:
    """Risk-per-trade sizing with a notional cap. Returns quantity or None.

    ``price`` is passed in by the caller because it may have been resolved from a
    live quote; re-reading ``signal["entry_price"]`` here would return None for any
    signal that lacked one and silently skip the trade.

    ``remaining_exposure`` caps the new notional by the aggregate exposure budget
    left for the user, so sizing can never produce an order the risk gate rejects.
    """
    resolved = price if price else signal.get("entry_price")
    if not resolved or float(resolved) <= 0:
        return None
    price = float(resolved)
    risk_amount = account_value * (float(risk_pct or 1.0) / 100.0)
    stop = signal.get("stop_loss")
    distance = abs(price - float(stop)) if stop and float(stop) > 0 else 0.0
    max_notional = account_value * (float(max_pos_pct or 10.0) / 100.0)
    if remaining_exposure is not None:
        max_notional = min(max_notional, max(float(remaining_exposure), 0.0))
    if max_notional <= 0:
        return None
    if distance > 0:
        qty = risk_amount / distance
    else:
        qty = max_notional / price
    qty = min(qty, max_notional / price)
    if qty <= 0:
        return None
    # Floor, don't round: rounding up can push the notional a hair over the
    # cap and trip the position-size gate for high-priced symbols.
    qty = math.floor(qty * 1_000_000) / 1_000_000
    return qty if qty > 0 else None


async def _log(db: SupabaseDB, *, user_id: str, signal: dict, status: str,
               quantity: float | None = None, entry_price: float | None = None,
               route: str = "paper", reason: str | None = None,
               trade_id: str | None = None) -> None:
    try:
        await db.insert(AUTO_TRADE_LOG, {
            "id": gen_uuid(),
            "user_id": user_id,
            "signal_id": signal.get("id"),
            "symbol": signal.get("symbol"),
            "market": signal.get("market"),
            "direction": (signal.get("direction") or "buy").lower(),
            "confidence": signal.get("confidence"),
            "quantity": quantity,
            "entry_price": entry_price,
            "route": route,
            "status": status,
            "reason": reason[:400] if reason else None,
            "trade_id": trade_id,
            "created_at": now_iso(),
        })
    except Exception:
        # UNIQUE(user_id, signal_id) collision - another runner already logged this signal.
        pass


def _is_unique_violation(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    text = f"{code or ''} {exc}".lower()
    return ("23505" in text or "duplicate key" in text
            or "unique constraint" in text)


async def _claim(db: SupabaseDB, *, user_id: str, signal: dict, route: str,
                 quantity: float | None, entry_price: float | None) -> str | None:
    """Atomically claim (user, signal) by inserting a ``pending`` ledger row.

    ``AUTO_TRADE_LOG`` is UNIQUE(user_id, signal_id), so the insert is the lock
    that stops two concurrent scan runners (scheduled tick, fast lane, admin
    trigger) from placing duplicate orders for the same signal. Returns the new
    row id, or None when another runner already claimed it.
    """
    row = {
        "id": gen_uuid(),
        "user_id": user_id,
        "signal_id": signal.get("id"),
        "symbol": signal.get("symbol"),
        "market": signal.get("market"),
        "direction": (signal.get("direction") or "buy").lower(),
        "confidence": signal.get("confidence"),
        "quantity": quantity,
        "entry_price": entry_price,
        "route": route,
        "status": "pending",
        "reason": None,
        "trade_id": None,
        "created_at": now_iso(),
    }
    for status in ("pending", "error"):
        row["status"] = status
        try:
            await db.insert(AUTO_TRADE_LOG, row)
            return row["id"]
        except Exception as exc:
            if _is_unique_violation(exc):
                return None
            if status == "pending":
                # Databases created before 'pending' joined the status CHECK
                # constraint reject the claim row. Retry with a placeholder the
                # constraint allows; _finish overwrites it with the real
                # outcome as soon as the order resolves.
                log.warning(
                    "auto_trade claim: 'pending' rejected (%s); retrying with placeholder",
                    str(exc)[:160],
                )
                continue
            log.error("auto_trade claim insert failed: %s", str(exc)[:200])
            return None
    return None


async def _finish(db: SupabaseDB, row_id: str, *, status: str,
                  reason: str | None = None, trade_id: str | None = None) -> None:
    """Resolve a claimed ledger row with its final outcome."""
    try:
        await db.update(
            AUTO_TRADE_LOG,
            {
                "status": status,
                "reason": reason[:400] if reason else None,
                "trade_id": trade_id,
            },
            where={"id": row_id},
        )
    except Exception:
        pass


async def execute_for_signal(db: SupabaseDB, signal: dict, settings_rows: list[dict],
                             users_by_id: dict[str, dict]) -> None:
    """Evaluate one newly-saved signal against every enabled user's settings."""
    for s in settings_rows:
        user = users_by_id.get(s.get("user_id"))
        if not user or not user.get("is_active"):
            continue

        claim_id: str | None = None
        try:
            # Tier gate (auto-trade mirrors the same tier ladder as the engines).
            market = signal.get("market")
            if not _tier_allows(user.get("tier"), market):
                continue

            # Confidence-split signals are promoted behind a paid tier; a lower
            # tier must not reach them through the auto-trade side door.
            if (_TIER_RANK.get(signal.get("tier_required") or "free", 0)
                    > _TIER_RANK.get(user.get("tier") or "free", 0)):
                continue

            # Market enabled + confidence gate.
            if market not in s.get("markets", MARKETS):
                continue
            conf = float(signal.get("confidence") or 0)
            if conf < float(s.get("min_confidence") or 0):
                continue

            term = signal_terms.normalize_term(signal.get("term"))
            allowed_terms = signal_terms.normalize_terms(s.get("terms"))
            if allowed_terms and term not in allowed_terms:
                continue

            allowed_symbols = normalize_symbols(s.get("symbols"))
            if not symbol_allowed(signal.get("symbol"), allowed_symbols):
                continue

            # Dedupe: a prior scan that placed/skipped/rejected this signal is authoritative.
            existing = await db.fetch_one(
                AUTO_TRADE_LOG, {"user_id": s["user_id"], "signal_id": signal.get("id")}
            )
            if existing:
                continue

            route = s.get("route") or "paper"
            # Fast scalps are paper-only by design: 1m/5m signals are a
            # research/forward-test lane, never an unattended live order.
            # The strategy prefix is a belt-and-braces check for rows saved
            # before the term migration landed.
            is_fast = (
                signal_terms.paper_only(term)
                or str(signal.get("strategy") or "").startswith("Fast ")
            )
            if is_fast:
                route = "paper"
            if route == "live" and _TIER_RANK.get(user.get("tier") or "free", 0) < _LIVE_MIN_TIER_RANK:
                await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                           route=route, reason="live routing requires a paid plan")
                continue
            if route == "live" and str(signal.get("data_source") or "live").lower() != "live":
                await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                           route=route, reason="live routing requires live market data")
                continue
            conn = None
            if route == "live":
                # Live route only ever uses live connections; a demo/paper
                # connection is never picked up here, and markets without a
                # live connection are skipped rather than silently papered.
                conn = await active_connection(
                    db, s["user_id"], market, symbol=signal.get("symbol"),
                    is_paper=False,
                )
                if not conn:
                    await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                               route=route, reason=f"no validated live {market} connection")
                    continue
            else:
                # Paper route executes on a paper broker connection for this
                # market when one is connected (e.g. Bybit Demo for crypto).
                # Markets without a paper connection stay on the simulated
                # paper ledger. Live connections are never touched.
                conn = await active_connection(
                    db, s["user_id"], market, symbol=signal.get("symbol"),
                    is_paper=True,
                )

            # Price must be per-user: it is resolved inside the loop, so hoisting it
            # would leak one user's quote into the next iteration.
            price = signal.get("entry_price")
            if not price or float(price) <= 0:
                live = await live_price(market, signal.get("symbol"))
                if not live or live <= 0:
                    await _log(db, user_id=s["user_id"], signal=signal, status="error",
                               route=route, reason="price unavailable")
                    continue
                price = live
            price = float(price)

            # Reject protective levels on the wrong side of the entry; the broker
            # would otherwise fill the stop immediately at the worst price.
            side = (signal.get("direction") or "buy").lower()
            stop = signal.get("stop_loss")
            target = signal.get("take_profit")
            if stop and float(stop) > 0:
                if (side == "buy" and float(stop) >= price) or (side == "sell" and float(stop) <= price):
                    await _log(db, user_id=s["user_id"], signal=signal, status="rejected",
                               route=route, reason="signal stop-loss is on the wrong side of the entry price")
                    continue
            if target and float(target) > 0:
                if (side == "buy" and float(target) <= price) or (side == "sell" and float(target) >= price):
                    await _log(db, user_id=s["user_id"], signal=signal, status="rejected",
                               route=route, reason="signal take-profit is on the wrong side of the entry price")
                    continue

            # Size from risk-per-trade %, capped by the user's max position % AND
            # by the remaining aggregate exposure budget. Live routing uses the
            # venue's real equity, never the fixed platform baseline. Paper
            # routing uses the paper connection's balance when it can be read
            # and falls back to the demo baseline otherwise.
            stop_val = float(stop) if stop and float(stop) > 0 else None
            target_val = float(target) if target and float(target) > 0 else None
            adapter = (order_executor.get_adapter(conn.get("exchange"))
                       if conn is not None else None)
            is_mt5 = bool(conn is not None and adapter is not None
                          and getattr(adapter, "needs_server", False))
            snapshot = await broker_account_snapshot(conn) if is_mt5 else None
            broker_value = None
            if snapshot and float(snapshot.get("equity") or 0) > 0:
                broker_value = float(snapshot["equity"])
            elif conn is not None:
                broker_value = await broker_account_value(conn)
            if route == "live" and conn is not None and broker_value is None:
                await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                           route=route, reason="could not read live account equity")
                continue
            demo_ledger = is_demo_ledger(route, conn)
            status = await risk_service.get_risk_status(
                db, s["user_id"], is_demo=demo_ledger, account_value=broker_value,
            )
            account_value = float(status.get("account_value") or 0)
            pos_size_pct = status.get("limits", {}).get("max_position_size_pct", 10.0)
            exposure_budget = risk_service.remaining_exposure(status)

            qty = None
            stop_for_order = stop_val
            target_for_order = target_val
            min_lot_mode = False
            sizing_note = None

            if is_mt5:
                normal_qty = None
                if exposure_budget > 0:
                    normal_qty = _size_trade(
                        signal, account_value, s.get("per_trade_risk_pct"),
                        pos_size_pct, price, remaining_exposure=exposure_budget,
                    )
                size_fn = getattr(adapter, "size_order", None)
                api_key, api_secret = order_executor.creds(conn)

                if normal_qty and stop_val and callable(size_fn):
                    try:
                        sized = await asyncio.to_thread(
                            size_fn, api_key, api_secret, conn.get("is_paper"),
                            symbol=signal.get("symbol"), side=side,
                            stop_loss=float(stop_val), take_profit=target_val,
                            quantity_units=float(normal_qty),
                        )
                    except Exception as e:
                        await _log(db, user_id=s["user_id"], signal=signal, status="error",
                                   route=route, reason=f"broker sizing failed: {str(e)[:200]}")
                        continue
                    if sized.get("feasible"):
                        qty = float(sized.get("units") or normal_qty)
                    else:
                        why = str(sized.get("reason") or sized.get("detail") or "not feasible")
                        if not ("minimum" in why.lower() or "below" in why.lower()):
                            await _log(db, user_id=s["user_id"], signal=signal,
                                       status="skipped", quantity=normal_qty,
                                       entry_price=price, route=route, reason=why[:300])
                            continue
                elif normal_qty:
                    qty = normal_qty

                if qty is None and stop_val and callable(size_fn):
                    risk_pct = float(
                        s["min_lot_risk_pct"] if s.get("min_lot_risk_pct") is not None
                        else 50.0
                    )
                    risk_cap = max(account_value, 0.0) * risk_pct / 100.0
                    if risk_cap <= 0:
                        await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                                   route=route,
                                   reason="account value too small for the broker minimum lot")
                        continue
                    try:
                        sized = await asyncio.to_thread(
                            size_fn, api_key, api_secret, conn.get("is_paper"),
                            symbol=signal.get("symbol"), side=side,
                            stop_loss=float(stop_val), take_profit=target_val,
                            risk_amount=risk_cap,
                        )
                    except Exception as e:
                        await _log(db, user_id=s["user_id"], signal=signal, status="error",
                                   route=route, reason=f"min-lot sizing failed: {str(e)[:200]}")
                        continue
                    if not sized.get("feasible"):
                        await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                                   route=route, reason=str(
                                       sized.get("reason") or sized.get("detail")
                                       or "minimum lot not feasible"
                                   )[:300])
                        continue
                    expected_loss = float(sized.get("expected_loss") or 0)
                    margin_required = sized.get("margin_required")
                    margin_free = (snapshot.get("margin_free")
                                   if snapshot else sized.get("margin_free"))
                    broker_open = (int(snapshot.get("open_trade_count") or 0)
                                   if snapshot else 0)
                    allowed, reason = risk_service.pre_trade_check_min_lot(
                        status, expected_loss, risk_cap,
                        margin_required=margin_required, margin_free=margin_free,
                        broker_open_positions=broker_open,
                    )
                    if not allowed:
                        await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                                   quantity=float(sized.get("units") or 0) or None,
                                   entry_price=price, route=route, reason=reason)
                        continue
                    qty = float(sized.get("units") or 0)
                    if qty <= 0:
                        await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                                   route=route, reason="broker returned zero units for minimum lot")
                        continue
                    adjusted_stop = sized.get("stop_loss")
                    stop_for_order = (float(adjusted_stop) if adjusted_stop
                                      else float(stop_val))
                    tp_adjusted = sized.get("take_profit")
                    target_for_order = (float(tp_adjusted) if tp_adjusted
                                        else target_val)
                    min_lot_mode = True
                    lots = float(sized.get("lots") or 0)
                    sizing_note = (
                        f"min-lot mode: {lots:g} lots, loss at stop ${expected_loss:.2f} "
                        f"(cap ${risk_cap:.2f} / {risk_pct:g}%)"
                    )
                    if abs(stop_for_order - float(stop_val)) > 1e-12:
                        sizing_note += f", stop {float(stop_val):g}->{stop_for_order:g}"
                    if margin_required is not None:
                        sizing_note += f", margin ${float(margin_required):.2f}"

                if qty is None:
                    if exposure_budget <= 0 and not (stop_val and callable(size_fn)):
                        reason = "aggregate exposure limit reached"
                    elif stop_val and not callable(size_fn):
                        reason = "bridge does not support sizing checks - update the MT5 bridge"
                    else:
                        reason = "could not size position from signal"
                    await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                               route=route, reason=reason)
                    continue
            else:
                if exposure_budget <= 0:
                    await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                               route=route, reason="aggregate exposure limit reached")
                    continue
                qty = _size_trade(
                    signal, account_value, s.get("per_trade_risk_pct"), pos_size_pct, price,
                    remaining_exposure=exposure_budget,
                )
                if not qty:
                    await _log(db, user_id=s["user_id"], signal=signal, status="skipped",
                               route=route, reason="could not size position from signal")
                    continue

            if not min_lot_mode:
                # User-level risk gate (kill switch, position/trade counts, exposure).
                allowed, reason = await risk_service.pre_trade_check(
                    db, s["user_id"], market, qty, price, status=status
                )
                if not allowed:
                    await _log(db, user_id=s["user_id"], signal=signal, status="rejected",
                               quantity=qty, entry_price=price, route=route, reason=reason)
                    continue

            # Atomically claim (user, signal) before touching the broker. The unique
            # ledger row is the lock: a concurrent scan that already claimed it makes
            # this insert fail, so we bail instead of placing a second live order.
            claim_id = await _claim(
                db, user_id=s["user_id"], signal=signal, route=route,
                quantity=qty, entry_price=price,
            )
            if claim_id is None:
                continue

            # Central engine (cross-market kill switch, drawdown, correlation).
            # Demo/paper trades must not touch the live central ledger, otherwise
            # simulated P&L or positions could trip the live kill switch. The
            # min-lot fallback bypasses the platform's notional percentages (its
            # state is sized to a $100k baseline, not a small live account);
            # per-user one-position / daily-loss / margin gates still apply.
            if demo_ledger or min_lot_mode:
                decision = None
            else:
                decision = await asyncio.to_thread(
                    central.approve_trade, market, signal.get("symbol"),
                    side.upper(), qty, price, account_value
                )
            if decision is not None and not getattr(decision, "allowed", False):
                await _finish(db, claim_id, status="skipped",
                              reason=getattr(decision, "reason", "central risk gate"))
                continue

            result = await place_and_record(
                db, user=user, symbol=signal.get("symbol"), market=market,
                side=(signal.get("direction") or "buy"), quantity=qty,
                entry_price=float(price), route=route, conn=conn,
                stop_loss=stop_for_order,
                take_profit=target_for_order,
                strategy=f"auto:{signal.get('strategy') or 'ai'}", signal_id=signal.get("id"),
            )
            if result.get("status") != "filled":
                await _finish(db, claim_id, status="error",
                              reason=result.get("detail") or "order failed")
                continue

            placed_reason = result.get("warning") or sizing_note or "ok"
            if result.get("warning") and sizing_note:
                placed_reason = f"{result['warning']}; {sizing_note}"
            await _finish(db, claim_id, status="placed",
                          reason=placed_reason,
                          trade_id=result.get("trade_id"))
            await _notify(db, user, signal, result, route)
        except Exception as e:  # never let one user's failure break the scan
            if claim_id is not None:
                await _finish(db, claim_id, status="error",
                              reason=f"auto-trade error: {str(e)[:300]}")
            else:
                await _log(db, user_id=s["user_id"], signal=signal, status="error",
                           route=s.get("route") or "paper", reason=f"auto-trade error: {str(e)[:300]}")


async def _notify(db: SupabaseDB, user: dict, signal: dict, result: dict, route: str) -> None:
    desc = f"{signal.get('symbol')} {signal.get('direction')} @ {result.get('entry_price')}"
    ledger = "demo" if result.get("is_demo") else "live"
    horizon = signal_terms.horizon_label(signal.get("term"))
    try:
        await notif_service.create(
            db, user["id"], "auto_trade",
            f"Auto order placed: {desc}",
            f"{route} route ({ledger} ledger) · {signal.get('strategy')} · "
            f"{horizon} · via {result.get('venue') or 'paper'}",
        )
        await telegram_service.notify_user(
            db, user, "signals",
            f"\u2699\ufe0f <b>AI order placed</b>\n{desc}\nRoute: {route} ({ledger})",
        )
    except Exception:
        pass


async def run_for_scan(db: SupabaseDB, saved_signals: list[dict]) -> dict:
    """Called after signals are saved by run_scan. Returns per-status attempt counts."""
    counts = {"placed": 0, "skipped": 0, "rejected": 0, "error": 0}
    if not saved_signals:
        return counts

    settings_rows = await db.fetch_all(AUTO_TRADE_SETTINGS, where={"enabled": True})
    if not settings_rows:
        return counts
    user_ids = list({r["user_id"] for r in settings_rows})
    users = await db.fetch_all(USERS, where={"id": user_ids})
    users_by_id = {u["id"]: u for u in users}

    refresh_counts = dict(counts)
    for signal in saved_signals:
        before_ids = {
            r["id"]
            for r in await db.fetch_all(
                AUTO_TRADE_LOG, where={"signal_id": signal.get("id")}, columns="id"
            )
        }
        await execute_for_signal(db, signal, settings_rows, users_by_id)
        rows = await db.fetch_all(AUTO_TRADE_LOG, where={"signal_id": signal.get("id")})
        for row in rows:
            if row.get("id") in before_ids:
                continue
            status = row.get("status")
            if status in refresh_counts:
                refresh_counts[status] += 1
    return refresh_counts