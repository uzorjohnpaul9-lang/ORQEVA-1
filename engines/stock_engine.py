"""
Stock Engine - US equities via Alpaca API.
Market hours: 9AM-4PM EST, weekdays only.
"""
import os
from datetime import datetime, timedelta, timezone
from typing import List, Optional
import logging

import requests

from .base_engine import BaseEngine, Signal
from .engine_config import (
    StockEngineConfig, EngineRiskParams, IndicatorConfig, is_global_stock_symbol,
)

logger = logging.getLogger(__name__)

# US market holidays (simplified - major ones)
MARKET_HOLIDAYS = {
    (1, 1), (1, 20), (2, 17), (4, 21), (5, 26),
    (6, 19), (7, 4), (9, 1), (11, 27), (12, 25),
}

_GLOBAL_SESSION_MINUTES = {
    "GB": (8 * 60, 16 * 60 + 30), "L": (8 * 60, 16 * 60 + 30),
    "DE": (7 * 60, 15 * 60 + 30), "F": (7 * 60, 15 * 60 + 30),
    "FR": (7 * 60, 15 * 60 + 30), "PA": (7 * 60, 15 * 60 + 30),
    "NL": (7 * 60, 15 * 60 + 30), "AS": (7 * 60, 15 * 60 + 30),
    "CH": (7 * 60, 15 * 60 + 30), "SW": (7 * 60, 15 * 60 + 30), "S": (7 * 60, 15 * 60 + 30),
    "IT": (7 * 60, 15 * 60 + 30), "MI": (7 * 60, 15 * 60 + 30),
    "ES": (7 * 60, 15 * 60 + 30), "MC": (7 * 60, 15 * 60 + 30),
    "HK": (1 * 60 + 30, 8 * 60),
    "JP": (0, 6 * 60), "T": (0, 6 * 60),
    "CA": (14 * 60 + 30, 20 * 60), "TO": (14 * 60 + 30, 20 * 60), "V": (14 * 60 + 30, 20 * 60),
    "KS": (0, 6 * 60), "TW": (1 * 60, 7 * 60), "NS": (3 * 60 + 45, 10 * 60),
}


def _global_session_open(symbol: str) -> bool:
    value = (symbol or "").strip().upper().replace(":", ".")
    suffix = value.rsplit(".", 1)[1] if "." in value else ""
    now = datetime.now(timezone.utc)
    weekday = now.weekday()
    minutes = now.hour * 60 + now.minute
    if suffix in ("AU", "AX"):
        return (weekday < 5 and minutes >= 23 * 60) or (weekday <= 5 and minutes < 5 * 60)
    window = _GLOBAL_SESSION_MINUTES.get(suffix)
    if not window or weekday >= 5:
        return False
    return window[0] <= minutes < window[1]


class StockEngine(BaseEngine):
    """Stock-specific engine using Alpaca API for data."""

    def __init__(self, config: Optional[StockEngineConfig] = None):
        self._config = config or StockEngineConfig()
        self._client = None
        self._data_client = None
        self._connect()

    def _connect(self):
        """Connect to Alpaca API."""
        try:
            from alpaca.trading.client import TradingClient
            from alpaca.data.historical import StockHistoricalDataClient

            api_key = os.getenv("ALPACA_API_KEY", "")
            secret_key = os.getenv("ALPACA_SECRET_KEY", "")

            if api_key and secret_key:
                self._client = TradingClient(api_key, secret_key, paper=True)
                self._data_client = StockHistoricalDataClient(api_key, secret_key)
                logger.info("Stock engine: Alpaca connected")
            else:
                logger.warning("Stock engine: No Alpaca credentials, using simulated data")
        except Exception as e:
            logger.warning(f"Stock engine: Alpaca connection failed: {e}")

    @property
    def market_type(self) -> str:
        return "stock"

    @property
    def risk_params(self) -> EngineRiskParams:
        return self._config.risk

    @property
    def indicator_config(self) -> IndicatorConfig:
        return self._config.indicators

    def get_symbols(self) -> List[str]:
        us_raw = os.getenv("STOCK_SYMBOLS", "")
        global_raw = os.getenv("STOCK_GLOBAL_SYMBOLS", "")
        us = ([s.strip().upper() for s in us_raw.split(",") if s.strip()]
              if us_raw else list(self._config.symbols))
        global_syms = ([s.strip().upper() for s in global_raw.split(",") if s.strip()]
                       if global_raw else list(self._config.global_symbols))
        seen = set()
        result = []
        for sym in us + global_syms:
            if sym not in seen:
                seen.add(sym)
                result.append(sym)
        return result

    def is_market_hours(self, symbol: Optional[str] = None) -> bool:
        if symbol and is_global_stock_symbol(symbol):
            return _global_session_open(symbol)
        now = datetime.now()
        us_open = (
            now.weekday() < 5
            and (now.month, now.day) not in MARKET_HOLIDAYS
            and self._config.market_open_hour <= now.hour < self._config.market_close_hour
        )
        if symbol or us_open:
            return us_open
        return any(_global_session_open(s) for s in self._config.global_symbols)

    def fetch_prices(self, symbol: str, lookback: int = 40) -> List[float]:
        """Fetch daily closing prices from Alpaca, then keyless tradFI, then Twelve Data."""
        if not self.is_market_hours(symbol):
            return []
        if self._data_client and not is_global_stock_symbol(symbol):
            try:
                from alpaca.data.requests import StockBarsRequest
                from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

                request = StockBarsRequest(
                    symbol_or_symbols=[symbol],
                    timeframe=TimeFrame(1, TimeFrameUnit.Day),
                    start=datetime.now() - timedelta(days=lookback + 10),
                )
                bars = self._data_client.get_stock_bars(request)
                if bars and symbol in bars:
                    self._last_source = "live"
                    return [bar.close for bar in bars[symbol]]
            except Exception as e:
                logger.error(f"Alpaca fetch failed for {symbol}: {e}")

        from . import tradfi_data
        closes, _ = tradfi_data.fetch_closes(symbol, lookback, "stock")
        if closes:
            self._last_source = "live"
            return closes

        closes = self._twelve_data_prices(symbol, lookback)
        if closes:
            self._last_source = "live"
            return closes
        self._last_source = "simulated"
        return self._simulated_prices(symbol, lookback)

    def _twelve_data_prices(self, symbol: str, lookback: int) -> List[float]:
        """Twelve Data fallback for equities while Alpaca is unavailable."""
        api_key = os.getenv("TWELVE_DATA_API_KEY", "")
        if not api_key:
            return []
        try:
            r = requests.get(
                "https://api.twelvedata.com/time_series",
                params={
                    "symbol": symbol,
                    "interval": "1day",
                    "outputsize": min(lookback + 10, 200),
                    "apikey": api_key,
                },
                timeout=15,
            )
            data = r.json()
            if "values" in data:
                return [float(v["close"]) for v in reversed(data["values"])][-lookback:]
        except Exception as e:
            logger.error(f"Twelve Data fetch failed for {symbol}: {e}")
        return []

    def _simulated_prices(self, symbol: str, lookback: int) -> List[float]:
        """Generate simulated prices when API unavailable."""
        import random
        base = hash(symbol) % 500 + 50
        prices = [base]
        for _ in range(lookback - 1):
            change = random.uniform(-0.03, 0.03)
            prices.append(prices[-1] * (1 + change))
        return prices

    def calculate_fees(self, symbol: str, quantity: float, price: float) -> float:
        """Stock fees: Alpaca = $0 commission, but SEC fee applies."""
        rp = self.risk_params
        flat = rp.fee_per_trade
        pct = quantity * price * rp.fee_percentage
        return flat + pct

    def calculate_slippage(self, symbol: str, quantity: float, price: float) -> float:
        """Estimate slippage based on market cap tier."""
        trade_value = quantity * price
        if trade_value > 100000:
            rate = self._config.slippage_large_cap
        elif trade_value > 20000:
            rate = self._config.slippage_mid_cap
        else:
            rate = self._config.slippage_small_cap
        return trade_value * rate

    def calculate_position_size(self, symbol: str, price: float, account_value: float) -> float:
        """Position size = max_position_size * account_value / price, capped by max_positions."""
        rp = self.risk_params
        max_value = account_value * rp.max_position_size
        quantity = max_value / price
        return round(quantity, 2)
