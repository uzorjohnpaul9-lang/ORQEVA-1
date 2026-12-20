from datetime import datetime
from pydantic import BaseModel, EmailStr, Field, model_validator


# ── Auth ──
class UserRegister(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8, max_length=100)


class UserLogin(BaseModel):
    email: str
    password: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: str
    email: str
    username: str
    tier: str
    is_active: bool
    is_admin: bool
    created_at: datetime

    class Config:
        from_attributes = True


# ── Signals ──
class SignalResponse(BaseModel):
    id: str
    symbol: str
    market: str
    direction: str
    confidence: float
    effective_confidence: float | None = None
    age_hours: float | None = None
    entry_price: float | None
    stop_loss: float | None
    take_profit: float | None
    strategy: str | None
    status: str
    tier_required: str
    term: str = "very_long"
    timeframe: str | None = None
    resolution_interval: str | None = None
    horizon: str | None = None
    term_label: str | None = None
    paper_only: bool = False
    category: str | None = None
    outcome: str | None = None
    exit_price: float | None = None
    resolved_at: datetime | None = None
    r_multiple: float | None = None
    data_source: str | None = None
    indicators: dict | None
    created_at: datetime

    class Config:
        from_attributes = True


# ── Trades ──
class TradeResponse(BaseModel):
    id: str
    symbol: str
    market: str
    side: str
    quantity: float
    entry_price: float
    exit_price: float | None
    pnl: float | None
    status: str
    strategy: str | None
    is_demo: bool | None = None
    opened_at: datetime
    closed_at: datetime | None

    class Config:
        from_attributes = True


# ── Notifications ──
class NotificationResponse(BaseModel):
    id: str
    type: str
    title: str
    message: str
    is_read: bool
    channel: str
    created_at: datetime

    class Config:
        from_attributes = True


class MarkNotificationRead(BaseModel):
    notification_id: str


# ── User Preferences ──
class PreferencesResponse(BaseModel):
    telegram_signals: bool
    telegram_tp_sl: bool
    telegram_market_analysis: bool
    telegram_risk_alerts: bool
    telegram_system_alerts: bool
    email_notifications: bool
    web_notifications: bool
    default_market: str
    risk_tolerance: str
    theme: str
    watchlist: list[str] = []
    directions: list[str] = []
    min_confidence: float = 0.0
    terms: list[str] = []
    telegram_weekly_digest: bool = False

    class Config:
        from_attributes = True


class PreferencesUpdate(BaseModel):
    telegram_signals: bool | None = None
    telegram_tp_sl: bool | None = None
    telegram_market_analysis: bool | None = None
    telegram_risk_alerts: bool | None = None
    telegram_system_alerts: bool | None = None
    email_notifications: bool | None = None
    web_notifications: bool | None = None
    default_market: str | None = Field(None, pattern="^(all|stock|forex|crypto|commodity)$")
    risk_tolerance: str | None = Field(None, pattern="^(conservative|moderate|aggressive)$")
    theme: str | None = Field(None, pattern="^(dark|light)$")
    watchlist: list[str] | None = Field(None, max_length=100)
    directions: list[str] | None = None
    min_confidence: float | None = Field(None, ge=0, le=1)
    terms: list[str] | None = None
    telegram_weekly_digest: bool | None = None


# ── Exchange Connections ──
class ExchangeConnect(BaseModel):
    exchange: str = Field(..., min_length=3, max_length=20)
    api_key: str = Field(..., min_length=1)
    api_secret: str | None = Field(None, max_length=5000)
    is_paper: bool = True

    @model_validator(mode="after")
    def _validate_key_length(self):
        if self.exchange != "ibkr" and len(self.api_key) < 10:
            raise ValueError("api_key must be at least 10 characters")
        return self


class ExchangeResponse(BaseModel):
    id: str
    exchange: str
    is_paper: bool
    is_active: bool
    connected_at: datetime
    last_checked: datetime | None

    class Config:
        from_attributes = True


# ── Auto-Trade ──
class AutoTradeSettings(BaseModel):
    enabled: bool = False
    route: str = Field("paper", pattern="^(paper|live)$")
    markets: list[str] = Field(default_factory=lambda: ["forex", "crypto", "stock", "commodity"])
    per_trade_risk_pct: float = Field(1.0, ge=0.1, le=10.0)
    min_lot_risk_pct: float = Field(50.0, ge=0.1, le=50.0)
    min_confidence: float = Field(0.0, ge=0.0, le=1.0)
    terms: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list, max_length=200)


class AutoTradeLogResponse(BaseModel):
    id: str
    symbol: str
    market: str
    direction: str
    confidence: float | None
    quantity: float | None
    entry_price: float | None
    route: str
    status: str
    reason: str | None
    trade_id: str | None
    created_at: datetime

    class Config:
        from_attributes = True


# ── Dashboard Overview ──
class DashboardOverview(BaseModel):
    total_signals: int
    active_signals: int
    open_trades: int
    total_pnl: float
    win_rate: float
    portfolio_value: float
