"""Load stage: persist pipeline output to the database.

Upserts :class:`TimeseriesRow` and :class:`EnrichedPosition` dataclasses into
``HOLDINGS_TIMESERIES`` and ``POSITIONS`` tables respectively. Uses natural-key
based upsert (query-then-insert-or-update) with a single commit per batch.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tracker.pipeline.stages import EnrichedPosition, TimeseriesRow
from tracker.scraper.mutual_fund import MFHoldingRow
from tracker.store.datastore import RetentionError, RetentionFailure
from tracker.store.tables import HoldingsTimeseries, MutualFundMonthly, Position, Stock


@dataclass
class LoadStats:
    """Statistics from a load (upsert) operation."""

    inserted: int
    updated: int
    total: int


def ensure_stock(
    stock_id: str,
    ticker: str | None,
    yahoo_symbol: str | None,
    engine: Engine,
) -> None:
    """Create a STOCKS row if absent, and update ticker/yahoo_symbol if provided."""
    session = Session(engine)
    try:
        stock = session.get(Stock, stock_id)
        if stock is None:
            stock = Stock(stock_id=stock_id, ticker=ticker, yahoo_symbol=yahoo_symbol)
            session.add(stock)
        else:
            if ticker is not None:
                stock.ticker = ticker
            if yahoo_symbol is not None:
                stock.yahoo_symbol = yahoo_symbol
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise RetentionError(
            RetentionFailure(
                operation="ensure_stock",
                message="failed to ensure stock row exists",
                detail=str(exc),
            )
        ) from exc
    finally:
        session.close()


def load_timeseries(rows: list[TimeseriesRow], engine: Engine) -> LoadStats:
    """Upsert TimeseriesRow -> HOLDINGS_TIMESERIES by natural key (investor, category, stock_id, quarter)."""
    # Ensure all referenced stocks exist first.
    seen_stocks: set[str] = set()
    for row in rows:
        key = row.stock_name
        if key not in seen_stocks:
            seen_stocks.add(key)
            ensure_stock(key, row.ticker, None, engine)

    inserted = 0
    updated = 0
    session = Session(engine)
    try:
        for row in rows:
            existing = (
                session.query(HoldingsTimeseries)
                .filter(
                    HoldingsTimeseries.investor == row.investor,
                    HoldingsTimeseries.category == row.category,
                    HoldingsTimeseries.stock_id == row.stock_name,
                    HoldingsTimeseries.quarter == row.quarter_key,
                )
                .one_or_none()
            )
            if existing is None:
                session.add(
                    HoldingsTimeseries(
                        investor=row.investor,
                        category=row.category,
                        stock_id=row.stock_name,
                        ticker=row.ticker,
                        quarter=row.quarter_key,
                        holding_pct=row.holding_pct,
                        qty=row.qty,
                        value_cr=row.value_cr,
                    )
                )
                inserted += 1
            else:
                existing.ticker = row.ticker
                existing.holding_pct = row.holding_pct
                existing.qty = row.qty
                existing.value_cr = row.value_cr
                updated += 1
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise RetentionError(
            RetentionFailure(
                operation="load_timeseries",
                message="failed to load timeseries rows",
                detail=str(exc),
            )
        ) from exc
    finally:
        session.close()

    return LoadStats(inserted=inserted, updated=updated, total=inserted + updated)


def load_positions(positions: list[EnrichedPosition], engine: Engine) -> LoadStats:
    """Upsert EnrichedPosition -> POSITIONS by natural key (investor, category, stock_id)."""
    # Ensure all referenced stocks exist first.
    seen_stocks: set[str] = set()
    for pos in positions:
        key = pos.stock_name
        if key not in seen_stocks:
            seen_stocks.add(key)
            ensure_stock(key, pos.ticker, pos.yahoo_symbol, engine)

    inserted = 0
    updated = 0
    session = Session(engine)
    try:
        for pos in positions:
            existing = (
                session.query(Position)
                .filter(
                    Position.investor == pos.investor,
                    Position.category == pos.category,
                    Position.stock_id == pos.stock_name,
                )
                .one_or_none()
            )
            if existing is None:
                session.add(
                    Position(
                        investor=pos.investor,
                        category=pos.category,
                        stock_id=pos.stock_name,
                        ticker=pos.ticker,
                        yahoo_symbol=pos.yahoo_symbol,
                        status=pos.status,
                        entry_quarter=pos.entry_quarter_key,
                        entry_price=pos.entry_price,
                        exit_price=pos.exit_price,
                        total_return_pct=pos.total_return_pct,
                        cagr_pct=pos.cagr_pct,
                        holding_days=pos.holding_days,
                        latest_holding_pct=pos.latest_holding_pct,
                        holding_value_cr=pos.holding_value_cr,
                        conviction_count=pos.conviction_count,
                        evaluable=pos.evaluable,
                    )
                )
                inserted += 1
            else:
                existing.ticker = pos.ticker
                existing.yahoo_symbol = pos.yahoo_symbol
                existing.status = pos.status
                existing.entry_quarter = pos.entry_quarter_key
                existing.entry_price = pos.entry_price
                existing.exit_price = pos.exit_price
                existing.total_return_pct = pos.total_return_pct
                existing.cagr_pct = pos.cagr_pct
                existing.holding_days = pos.holding_days
                existing.latest_holding_pct = pos.latest_holding_pct
                existing.holding_value_cr = pos.holding_value_cr
                existing.conviction_count = pos.conviction_count
                existing.evaluable = pos.evaluable
                updated += 1
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise RetentionError(
            RetentionFailure(
                operation="load_positions",
                message="failed to load positions",
                detail=str(exc),
            )
        ) from exc
    finally:
        session.close()

    return LoadStats(inserted=inserted, updated=updated, total=inserted + updated)


def load_mf_monthly(rows: list[MFHoldingRow], engine: Engine) -> LoadStats:
    """Upsert MFHoldingRow -> MUTUAL_FUND_MONTHLY by natural key (fund_name, stock_id, month)."""
    # Ensure all referenced stocks exist first.
    seen_stocks: set[str] = set()
    for row in rows:
        if row.stock_id not in seen_stocks:
            seen_stocks.add(row.stock_id)
            ensure_stock(row.stock_id, row.ticker, None, engine)

    inserted = 0
    updated = 0
    session = Session(engine)
    try:
        for row in rows:
            existing = (
                session.query(MutualFundMonthly)
                .filter(
                    MutualFundMonthly.fund_name == row.fund_name,
                    MutualFundMonthly.stock_id == row.stock_id,
                    MutualFundMonthly.month == row.month,
                )
                .one_or_none()
            )
            if existing is None:
                session.add(
                    MutualFundMonthly(
                        fund_name=row.fund_name,
                        stock_id=row.stock_id,
                        ticker=row.ticker,
                        month=row.month,
                        aum_cr=row.aum_cr,
                        aum_pct=row.aum_pct,
                        shares_held=row.shares_held,
                        month_change_pct=row.month_change_pct,
                    )
                )
                inserted += 1
            else:
                existing.ticker = row.ticker
                existing.aum_cr = row.aum_cr
                existing.aum_pct = row.aum_pct
                existing.shares_held = row.shares_held
                existing.month_change_pct = row.month_change_pct
                updated += 1
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise RetentionError(
            RetentionFailure(
                operation="load_mf_monthly",
                message="failed to load mutual fund monthly rows",
                detail=str(exc),
            )
        ) from exc
    finally:
        session.close()

    return LoadStats(inserted=inserted, updated=updated, total=inserted + updated)


__all__ = [
    "LoadStats",
    "ensure_stock",
    "load_mf_monthly",
    "load_positions",
    "load_timeseries",
]
