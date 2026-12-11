"""Core v2 data model: per-ticker evidence in, one explicit ActionCall out."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from pia.config import AssetClass

Action = Literal["BUY", "HOLD", "TRIM", "SELL"]
Confidence = Literal["High", "Med", "Low"]


class AnalystView(BaseModel):
    """Sell-side consensus for one stock (Yahoo Finance)."""

    strong_buy: int = 0
    buy: int = 0
    hold: int = 0
    sell: int = 0
    strong_sell: int = 0
    target_mean: float | None = None
    target_low: float | None = None
    target_high: float | None = None
    upgrades_30d: int = 0
    downgrades_30d: int = 0

    @property
    def total(self) -> int:
        return self.strong_buy + self.buy + self.hold + self.sell + self.strong_sell

    @property
    def buys(self) -> int:
        return self.strong_buy + self.buy

    @property
    def sells(self) -> int:
        return self.sell + self.strong_sell

    @property
    def consensus(self) -> float | None:
        """Rating balance in [-1, 1]: all Strong Buy = 1, all Strong Sell = -1."""
        if not self.total:
            return None
        raw = 2 * self.strong_buy + self.buy - self.sell - 2 * self.strong_sell
        return raw / (2 * self.total)


class TechnicalView(BaseModel):
    """Latest technical state derived from daily OHLCV."""

    price: float
    rsi: float | None = None
    macd_cross: Literal["bull", "bear"] | None = None
    macd_above_signal: bool | None = None
    ema50: float | None = None
    ema200: float | None = None
    atr: float | None = None
    pct_from_high: float | None = None  # vs period high, <= 0
    return_1m_pct: float | None = None
    vol_ann_pct: float | None = None
    sessions: int | None = None  # daily candles available (short for recent listings)


class NewsView(BaseModel):
    sentiment: float | None = None  # [-1, 1]
    headlines: int = 0
    risk: str | None = None  # one short line, e.g. "China export rules (2d ago)"


class Evidence(BaseModel):
    ticker: str
    name: str = ""
    asset_class: AssetClass = "stock"
    currency: str = "USD"
    technical: TechnicalView
    analysts: AnalystView | None = None
    news: NewsView = Field(default_factory=NewsView)


class ActionCall(BaseModel):
    ticker: str
    name: str = ""
    asset_class: AssetClass = "stock"
    action: Action
    confidence: Confidence
    score: float
    price: float
    currency: str = "USD"
    target: float | None = None
    upside_pct: float | None = None
    stop: float | None = None
    analysts: AnalystView | None = None
    reasons: list[str] = Field(default_factory=list, max_length=3)
    risk: str | None = None
