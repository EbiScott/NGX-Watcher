"""Domain models - the typed shapes data takes as it moves through the app.

Pydantic v2 models validate at the system boundary (API responses, user
input) so the rest of the code can trust its inputs. `AliasChoices` makes the
API models tolerant of key-name differences: NGN Market's company list uses
`price_change_percent`, `day_high` and `day_low`, while other endpoints may
use shorter names. `AliasChoices` absorbs that drift.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class Quote(BaseModel):
    """One stock's latest snapshot from the market data API."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    symbol: str = Field(
        validation_alias=AliasChoices("symbol", "ticker", "canonical_symbol")
    )
    name: str | None = Field(
        default=None, validation_alias=AliasChoices("name", "company_name")
    )
    price: float | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "price", "close", "last", "last_price", "current_price"
        ),
    )
    open: float | None = Field(
        default=None, validation_alias=AliasChoices("open", "day_open")
    )
    high: float | None = Field(
        default=None, validation_alias=AliasChoices("high", "day_high")
    )
    low: float | None = Field(
        default=None, validation_alias=AliasChoices("low", "day_low")
    )
    previous_close: float | None = Field(
        default=None, validation_alias=AliasChoices("previous_close", "prev_close")
    )
    volume: float | None = None
    change_pct: float | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "change_pct", "change_percentage", "changePercentage",
            "price_change_percent",
        ),
    )
    market_cap: float | None = Field(
        default=None, validation_alias=AliasChoices("market_cap", "marketCap")
    )
    sector: str | None = None
    currency: str = "NGN"

    @field_validator("symbol")
    @classmethod
    def _normalise_symbol(cls, v: str) -> str:
        return v.strip().upper()


class PriceBar(BaseModel):
    """One day of OHLCV for one stock."""

    symbol: str
    day: date
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float
    volume: float | None = None


class Fundamentals(BaseModel):
    """Slow-moving valuation facts for one stock."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    symbol: str = Field(validation_alias=AliasChoices("symbol", "ticker"))
    pe: float | None = Field(
        default=None,
        validation_alias=AliasChoices("pe", "pe_ratio", "price_earnings", "priceToEarnings"),
    )
    eps: float | None = Field(
        default=None, validation_alias=AliasChoices("eps", "earnings_per_share")
    )
    dividend_yield: float | None = Field(
        default=None,
        validation_alias=AliasChoices("dividend_yield", "div_yield", "dividendYield"),
    )
    market_cap: float | None = Field(
        default=None, validation_alias=AliasChoices("market_cap", "marketCap")
    )
    sector: str | None = None
    revenue: float | None = None

    @field_validator("symbol")
    @classmethod
    def _normalise_symbol(cls, v: str) -> str:
        return v.strip().upper()


class DividendEvent(BaseModel):
    """A declared dividend with its ex-date (buy before this date to qualify)."""

    symbol: str
    amount: float  # NGN per share
    currency: str = "NGN"
    ex_date: date
    payment_date: date | None = None
    source: str = "manual"  # manual | api | mock

    @field_validator("symbol")
    @classmethod
    def _normalise_symbol(cls, v: str) -> str:
        return v.strip().upper()


class NewsItem(BaseModel):
    """One headline from a news feed."""

    title: str
    link: str
    source: str | None = None
    published_at: datetime | None = None


Category = Literal["technical", "dividend", "fundamental", "news"]
Tier = Literal["realtime", "digest"]


class Signal(BaseModel):
    """A rule that fired. Engines emit these; the alert engine decides whether
    the user has already been told (dedup) and how urgently to tell them.

    `dedup_key` is the stable identity of this *occurrence* of the signal -
    two evaluations of the same real-world event must produce the same key,
    which is what stops one RSI dip from alerting every 30 minutes.
    """

    category: Category
    tier: Tier
    symbol: str | None = None
    headline: str
    detail: str = ""
    dedup_key: str
