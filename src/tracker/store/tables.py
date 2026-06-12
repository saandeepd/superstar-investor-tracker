"""SQLAlchemy ORM table definitions for the Data_Store.

These map the conceptual database tables from the design's ER diagram to
SQLAlchemy 2.0 declarative models. The unique constraints encode the natural
keys used for deduplication (Requirement 6.2):

- ``HOLDINGS``: ``(source, entity, stock_id, reporting_period)``
- ``MUTUAL_FUND_HOLDINGS``: ``(fund_name, stock_id, reporting_period)``
- ``BULK_DEALS``: ``(source, entity, stock_id, deal_date, deal_type, quantity, price)``

Flexible, schema-tolerant payloads (``extra_columns``, ``shareholding_overview``,
``enrichment_data``) are stored as JSON so new or renamed source columns are
never discarded (Requirement 7).
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON


class Base(DeclarativeBase):
    """Declarative base shared by every Data_Store table."""


class Holding(Base):
    """A Superstar's position in a stock for a reporting period (Requirement 1)."""

    __tablename__ = "HOLDINGS"
    __table_args__ = (
        UniqueConstraint(
            "source",
            "entity",
            "stock_id",
            "reporting_period",
            name="uq_holdings_natural_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    entity: Mapped[str] = mapped_column(String, nullable=False)
    stock_id: Mapped[str] = mapped_column(
        String, ForeignKey("STOCKS.stock_id"), nullable=False
    )
    reporting_period: Mapped[str | None] = mapped_column(String, nullable=True)
    extra_columns: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    scraped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class BulkDeal(Base):
    """A bulk or block deal reported by NSE/BSE (Requirement 2).

    Deals are point-in-time events, so quantity/price/date are part of identity.
    """

    __tablename__ = "BULK_DEALS"
    __table_args__ = (
        UniqueConstraint(
            "source",
            "entity",
            "stock_id",
            "deal_date",
            "deal_type",
            "quantity",
            "price",
            name="uq_bulk_deals_natural_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    entity: Mapped[str] = mapped_column(String, nullable=False)
    stock_id: Mapped[str] = mapped_column(
        String, ForeignKey("STOCKS.stock_id"), nullable=False
    )
    deal_type: Mapped[str | None] = mapped_column(String, nullable=True)
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    deal_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    extra_columns: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    shareholding_overview: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class MutualFundHolding(Base):
    """A mutual fund's holding change for a reporting month (Requirement 3)."""

    __tablename__ = "MUTUAL_FUND_HOLDINGS"
    __table_args__ = (
        UniqueConstraint(
            "fund_name",
            "stock_id",
            "reporting_period",
            name="uq_mutual_fund_holdings_natural_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fund_name: Mapped[str] = mapped_column(String, nullable=False)
    stock_id: Mapped[str] = mapped_column(
        String, ForeignKey("STOCKS.stock_id"), nullable=False
    )
    holding_change: Mapped[float | None] = mapped_column(Float, nullable=True)
    reporting_period: Mapped[str | None] = mapped_column(String, nullable=True)
    extra_columns: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Stock(Base):
    """A stock and its Yahoo Finance enrichment (Requirement 8)."""

    __tablename__ = "STOCKS"

    stock_id: Mapped[str] = mapped_column(String, primary_key=True)
    yahoo_symbol: Mapped[str | None] = mapped_column(String, nullable=True)
    ticker: Mapped[str | None] = mapped_column(String, nullable=True)
    current_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    industry: Mapped[str | None] = mapped_column(String, nullable=True)
    enrichment_data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    enrichment_status: Mapped[str | None] = mapped_column(String, nullable=True)

    price_history: Mapped[list["PriceHistory"]] = relationship(
        back_populates="stock", cascade="all, delete-orphan"
    )


class PriceHistory(Base):
    """A daily close price for a stock, used by the success-rate analysis."""

    __tablename__ = "PRICE_HISTORY"

    stock_id: Mapped[str] = mapped_column(
        String, ForeignKey("STOCKS.stock_id"), primary_key=True
    )
    price_date: Mapped[date] = mapped_column(Date, primary_key=True)
    close_price: Mapped[float | None] = mapped_column(Float, nullable=True)

    stock: Mapped["Stock"] = relationship(back_populates="price_history")


class SourceColumn(Base):
    """A source column observed by the Schema_Manager (Requirement 7)."""

    __tablename__ = "SOURCE_COLUMNS"

    source: Mapped[str] = mapped_column(String, primary_key=True)
    column_name: Mapped[str] = mapped_column(String, primary_key=True)
    first_seen: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class CollectionState(Base):
    """Per-source completion timestamp for cadence decisions (Requirement 4.4)."""

    __tablename__ = "COLLECTION_STATE"

    source: Mapped[str] = mapped_column(String, primary_key=True)
    period_key: Mapped[str | None] = mapped_column(String, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class CollectionError(Base):
    """A recorded per-target collection error (Requirements 1.6, 8.2)."""

    __tablename__ = "COLLECTION_ERRORS"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    target: Mapped[str | None] = mapped_column(String, nullable=True)
    message: Mapped[str | None] = mapped_column(String, nullable=True)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class HoldingsTimeseries(Base):
    """A single investor/stock/quarter observation in long format."""

    __tablename__ = "HOLDINGS_TIMESERIES"
    __table_args__ = (
        UniqueConstraint(
            "investor", "category", "stock_id", "quarter",
            name="uq_timeseries_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    investor: Mapped[str] = mapped_column(String, nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=False)
    stock_id: Mapped[str] = mapped_column(
        String, ForeignKey("STOCKS.stock_id"), nullable=False
    )
    ticker: Mapped[str | None] = mapped_column(String, nullable=True)
    quarter: Mapped[str] = mapped_column(String, nullable=False)
    holding_pct: Mapped[float] = mapped_column(Float, nullable=False)
    qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_cr: Mapped[float | None] = mapped_column(Float, nullable=True)


class Position(Base):
    """An enriched investor position in a stock."""

    __tablename__ = "POSITIONS"
    __table_args__ = (
        UniqueConstraint(
            "investor", "category", "stock_id",
            name="uq_position_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    investor: Mapped[str] = mapped_column(String, nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=False)
    stock_id: Mapped[str] = mapped_column(
        String, ForeignKey("STOCKS.stock_id"), nullable=False
    )
    ticker: Mapped[str | None] = mapped_column(String, nullable=True)
    yahoo_symbol: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    entry_quarter: Mapped[str | None] = mapped_column(String, nullable=True)
    entry_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_return_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    cagr_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    holding_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latest_holding_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    holding_value_cr: Mapped[float | None] = mapped_column(Float, nullable=True)
    conviction_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    evaluable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class MutualFundMonthly(Base):
    """A mutual fund's monthly holding of a stock."""

    __tablename__ = "MUTUAL_FUND_MONTHLY"
    __table_args__ = (
        UniqueConstraint(
            "fund_name", "stock_id", "month",
            name="uq_mf_monthly_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fund_name: Mapped[str] = mapped_column(String, nullable=False)
    stock_id: Mapped[str] = mapped_column(
        String, ForeignKey("STOCKS.stock_id"), nullable=False
    )
    ticker: Mapped[str | None] = mapped_column(String, nullable=True)
    month: Mapped[str] = mapped_column(String, nullable=False)
    aum_cr: Mapped[float | None] = mapped_column(Float, nullable=True)
    aum_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    shares_held: Mapped[float | None] = mapped_column(Float, nullable=True)
    month_change_pct: Mapped[float | None] = mapped_column(Float, nullable=True)


__all__ = [
    "Base",
    "Holding",
    "BulkDeal",
    "MutualFundHolding",
    "Stock",
    "PriceHistory",
    "SourceColumn",
    "CollectionState",
    "CollectionError",
    "HoldingsTimeseries",
    "Position",
    "MutualFundMonthly",
]
