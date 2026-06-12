"""DataStore - high-level persistence operations over the Data_Store tables.

This layer sits on top of the SQLAlchemy ORM models in
:mod:`tracker.store.tables` and the engine helpers in
:mod:`tracker.store.database`. It implements the persistence operations the
rest of the system depends on (design "Data_Store"):

- :meth:`DataStore.upsert_record` - persist a
  :class:`~tracker.models.NormalizedRecord`, routing it to the right table by
  source and deduplicating on the natural key (insert on a new key, update the
  existing row otherwise) (Requirements 6.1, 6.2, 6.3).
- :meth:`DataStore.record_completion` / :meth:`DataStore.last_completion` -
  record and read the per-source completion timestamp (Requirement 4.4).
- :meth:`DataStore.query_holdings` / :meth:`DataStore.query_deals` /
  :meth:`DataStore.query_funds` - read stored rows with optional filters
  (Requirement 6.3 / 13.2).
- :meth:`DataStore.attach_enrichment` - associate Yahoo Finance enrichment with
  a stock (Requirement 8.1).

Retention / IO failures are surfaced as a *structured* :class:`RetentionError`
(carrying a :class:`RetentionFailure`) rather than letting a raw database
exception escape. The error is catchable so callers can record-and-continue
without aborting the broader workflow (Requirement 6.4).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Iterator

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tracker.models import NormalizedRecord, SourceType, UpsertOutcome
from tracker.schema.manager import (
    _HOLDING_CHANGE_ALIASES,
    _canonical_name,
    parse_number,
)

from .database import init_db
from .tables import (
    BulkDeal,
    CollectionError,
    CollectionState,
    Holding,
    MutualFundHolding,
    Stock,
)

# Source types whose records are stored in the HOLDINGS table.
_HOLDING_SOURCES = frozenset(
    {SourceType.INDIVIDUAL, SourceType.INSTITUTIONAL, SourceType.FII}
)


# --- Structured retention / IO error (Requirement 6.4) ----------------------


@dataclass(frozen=True)
class RetentionFailure:
    """A structured description of a persistence (retention/IO) failure.

    ``operation`` names the DataStore operation that failed (e.g.
    ``"upsert_record"``), ``message`` is a human-readable summary, and
    ``detail`` carries the underlying database error text when available.
    """

    operation: str
    message: str
    detail: str | None = None


class RetentionError(Exception):
    """Raised when a Data_Store operation cannot guarantee retention/IO.

    Carries a structured :class:`RetentionFailure` so callers can record the
    failure and continue (record-and-continue) instead of aborting the run
    (Requirement 6.4). The original database exception is preserved as the
    cause (``__cause__``) for diagnostics.
    """

    def __init__(self, failure: RetentionFailure) -> None:
        super().__init__(f"{failure.operation}: {failure.message}")
        self.failure = failure


# --- Query filters ----------------------------------------------------------


@dataclass
class HoldingFilters:
    """Optional filters for :meth:`DataStore.query_holdings`.

    Any field left ``None`` is not applied, so an empty ``HoldingFilters`` (or
    ``None``) returns every stored holding.
    """

    source: SourceType | str | None = None
    entity: str | None = None
    stock_id: str | None = None
    reporting_period: str | None = None


@dataclass
class DealFilters:
    """Optional filters for :meth:`DataStore.query_deals`."""

    source: SourceType | str | None = None
    entity: str | None = None
    stock_id: str | None = None
    deal_type: str | None = None
    deal_date: date | None = None


@dataclass
class FundFilters:
    """Optional filters for :meth:`DataStore.query_funds`."""

    fund_name: str | None = None
    stock_id: str | None = None
    reporting_period: str | None = None


# --- Enrichment payload (Requirement 8.1) -----------------------------------


@dataclass
class EnrichmentData:
    """Yahoo Finance enrichment to associate with a stock (Requirement 8.1).

    Only non-``None`` fields are written, except ``enrichment_status`` which is
    always applied when provided so a stock can be marked (e.g. ``"completed"``
    or ``"no_data"``). ``enrichment_data`` is the flexible JSON payload of
    supplementary attributes.
    """

    industry: str | None = None
    enrichment_data: dict | None = None
    enrichment_status: str | None = None
    yahoo_symbol: str | None = None


def _source_value(source: SourceType | str) -> str:
    """Normalize a source enum/string to its stored string value."""
    return source.value if isinstance(source, SourceType) else str(source)


def _extract_holding_change(extra_columns: dict[str, str | None] | None) -> float | None:
    """Pull the holding-change value out of a mutual-fund record's columns.

    ``NormalizedRecord`` has no dedicated holding-change field, so the value is
    preserved by name in ``extra_columns``. This resolves it using the same
    tolerant alias matching the Schema_Manager uses, then parses it to a float.
    """
    if not extra_columns:
        return None
    lookup: dict[str, str | None] = {}
    for name, value in extra_columns.items():
        key = _canonical_name(name)
        if key not in lookup:
            lookup[key] = value
    for alias in _HOLDING_CHANGE_ALIASES:
        key = _canonical_name(alias)
        if key in lookup:
            number = parse_number(lookup[key])
            if number is not None:
                return number
    return None


class DataStore:
    """High-level persistence operations over the local SQLite Data_Store.

    Construct with an existing SQLAlchemy :class:`~sqlalchemy.Engine` or a
    database path (a path initializes the schema and enables WAL via
    :func:`tracker.store.database.init_db`). Each operation runs in its own
    short-lived session. Database failures are surfaced as a structured
    :class:`RetentionError` rather than a raw driver exception.
    """

    def __init__(self, engine_or_path: Engine | str | os.PathLike[str]) -> None:
        if isinstance(engine_or_path, Engine):
            self._engine = engine_or_path
        else:
            self._engine = init_db(engine_or_path)

    @property
    def engine(self) -> Engine:
        """The SQLAlchemy engine backing this store."""
        return self._engine

    @contextmanager
    def _write_session(self, operation: str) -> Iterator[Session]:
        """Yield a session for a write op, translating DB errors to RetentionError.

        Commits on success; on any :class:`SQLAlchemyError` it rolls back and
        raises a :class:`RetentionError` carrying a structured failure so the
        caller can record-and-continue (Requirement 6.4).
        """
        session = Session(self._engine)
        try:
            yield session
            session.commit()
        except SQLAlchemyError as exc:
            session.rollback()
            raise RetentionError(
                RetentionFailure(
                    operation=operation,
                    message="database write failed; retention not guaranteed",
                    detail=str(exc),
                )
            ) from exc
        finally:
            session.close()

    @contextmanager
    def _read_session(self, operation: str) -> Iterator[Session]:
        """Yield a read-only session, translating DB errors to RetentionError."""
        session = Session(self._engine)
        try:
            yield session
        except SQLAlchemyError as exc:
            raise RetentionError(
                RetentionFailure(
                    operation=operation,
                    message="database read failed; retention not guaranteed",
                    detail=str(exc),
                )
            ) from exc
        finally:
            session.close()

    # --- Persistence (Requirements 6.1, 6.2, 6.3) ---------------------------

    def upsert_record(self, rec: NormalizedRecord) -> UpsertOutcome:
        """Persist ``rec``, deduplicating on its natural key.

        Routes the record to the correct table by ``rec.source`` (holdings for
        INDIVIDUAL/INSTITUTIONAL/FII, mutual-fund holdings for MUTUAL_FUND,
        bulk/block deals for BULK_BLOCK), ensures a STOCKS row exists for the
        referenced ``stock_id`` (creating it if missing to satisfy the foreign
        key), then inserts a new row for a new natural key or updates the
        existing row otherwise.

        Returns :class:`UpsertOutcome.INSERTED` or
        :class:`UpsertOutcome.UPDATED`. Raises :class:`RetentionError` (without
        aborting the caller) on a database failure.
        """
        with self._write_session("upsert_record") as session:
            self._ensure_stock(session, rec.stock_id)
            if rec.source in _HOLDING_SOURCES:
                return self._upsert_holding(session, rec)
            if rec.source is SourceType.MUTUAL_FUND:
                return self._upsert_fund(session, rec)
            if rec.source is SourceType.BULK_BLOCK:
                return self._upsert_deal(session, rec)
            raise ValueError(f"Unsupported source type for upsert: {rec.source!r}")

    @staticmethod
    def _ensure_stock(session: Session, stock_id: str) -> None:
        """Create a STOCKS row for ``stock_id`` if one does not already exist."""
        if session.get(Stock, stock_id) is None:
            session.add(Stock(stock_id=stock_id))
            session.flush()

    @staticmethod
    def _upsert_holding(session: Session, rec: NormalizedRecord) -> UpsertOutcome:
        source = _source_value(rec.source)
        existing = (
            session.query(Holding)
            .filter(
                Holding.source == source,
                Holding.entity == rec.entity,
                Holding.stock_id == rec.stock_id,
                Holding.reporting_period == rec.reporting_period,
            )
            .one_or_none()
        )
        if existing is None:
            session.add(
                Holding(
                    source=source,
                    entity=rec.entity,
                    stock_id=rec.stock_id,
                    reporting_period=rec.reporting_period,
                    extra_columns=dict(rec.extra_columns),
                    scraped_at=rec.scraped_at,
                )
            )
            return UpsertOutcome.INSERTED
        existing.extra_columns = dict(rec.extra_columns)
        existing.scraped_at = rec.scraped_at
        return UpsertOutcome.UPDATED

    @staticmethod
    def _upsert_fund(session: Session, rec: NormalizedRecord) -> UpsertOutcome:
        fund_name = rec.entity
        holding_change = _extract_holding_change(rec.extra_columns)
        existing = (
            session.query(MutualFundHolding)
            .filter(
                MutualFundHolding.fund_name == fund_name,
                MutualFundHolding.stock_id == rec.stock_id,
                MutualFundHolding.reporting_period == rec.reporting_period,
            )
            .one_or_none()
        )
        if existing is None:
            session.add(
                MutualFundHolding(
                    fund_name=fund_name,
                    stock_id=rec.stock_id,
                    holding_change=holding_change,
                    reporting_period=rec.reporting_period,
                    extra_columns=dict(rec.extra_columns),
                )
            )
            return UpsertOutcome.INSERTED
        existing.holding_change = holding_change
        existing.extra_columns = dict(rec.extra_columns)
        return UpsertOutcome.UPDATED

    @staticmethod
    def _upsert_deal(session: Session, rec: NormalizedRecord) -> UpsertOutcome:
        source = _source_value(rec.source)
        existing = (
            session.query(BulkDeal)
            .filter(
                BulkDeal.source == source,
                BulkDeal.entity == rec.entity,
                BulkDeal.stock_id == rec.stock_id,
                BulkDeal.deal_date == rec.deal_date,
                BulkDeal.deal_type == rec.deal_type,
                BulkDeal.quantity == rec.quantity,
                BulkDeal.price == rec.price,
            )
            .one_or_none()
        )
        shareholding = None
        if rec.extra_columns:
            shareholding = rec.extra_columns.get("shareholding_overview")
        if existing is None:
            session.add(
                BulkDeal(
                    source=source,
                    entity=rec.entity,
                    stock_id=rec.stock_id,
                    deal_type=rec.deal_type,
                    quantity=rec.quantity,
                    price=rec.price,
                    deal_date=rec.deal_date,
                    extra_columns=dict(rec.extra_columns),
                    shareholding_overview=shareholding,
                )
            )
            return UpsertOutcome.INSERTED
        existing.extra_columns = dict(rec.extra_columns)
        if shareholding is not None:
            existing.shareholding_overview = shareholding
        return UpsertOutcome.UPDATED

    # --- Completion tracking (Requirement 4.4) ------------------------------

    def record_completion(
        self, source: SourceType | str, period_key: str | None, ts: datetime
    ) -> None:
        """Record the completion timestamp for ``source`` (Requirement 4.4).

        Upserts the single COLLECTION_STATE row keyed by source, storing the
        ``period_key`` collected and the completion timestamp ``ts``.
        """
        source_value = _source_value(source)
        with self._write_session("record_completion") as session:
            existing = session.get(CollectionState, source_value)
            if existing is None:
                session.add(
                    CollectionState(
                        source=source_value,
                        period_key=period_key,
                        completed_at=ts,
                    )
                )
            else:
                existing.period_key = period_key
                existing.completed_at = ts

    def last_completion(self, source: SourceType | str) -> datetime | None:
        """Return the most recent completion timestamp for ``source``.

        Returns ``None`` when no completion has been recorded for the source
        (Requirement 4.4).
        """
        source_value = _source_value(source)
        with self._read_session("last_completion") as session:
            state = session.get(CollectionState, source_value)
            return state.completed_at if state is not None else None

    # --- Collection error recording (Requirements 1.6, 8.2) -----------------

    def record_collection_error(
        self,
        run_id: str,
        source: SourceType | str | None,
        target: str | None,
        message: str,
        *,
        occurred_at: datetime | None = None,
    ) -> None:
        """Record a per-target collection error for a run (Requirements 1.6, 8.2).

        Writes a row to ``COLLECTION_ERRORS`` capturing the ``run_id``, the
        ``source`` and ``target`` that failed, and a human-readable
        ``message``. This is how the orchestrator isolates a per-target failure:
        the error is persisted and the run continues with the remaining targets.
        """
        source_value = _source_value(source) if source is not None else None
        with self._write_session("record_collection_error") as session:
            session.add(
                CollectionError(
                    run_id=run_id,
                    source=source_value,
                    target=target,
                    message=message,
                    occurred_at=occurred_at or datetime.now(timezone.utc),
                )
            )

    def query_collection_errors(
        self, run_id: str | None = None
    ) -> list[CollectionError]:
        """Return recorded COLLECTION_ERRORS rows, optionally filtered by run.

        With ``run_id`` set, only that run's errors are returned (in insertion
        order); with ``None`` every recorded error is returned.
        """
        with self._read_session("query_collection_errors") as session:
            query = session.query(CollectionError)
            if run_id is not None:
                query = query.filter(CollectionError.run_id == run_id)
            rows = query.order_by(CollectionError.id).all()
            session.expunge_all()
            return rows

    # --- Queries (Requirement 6.3 / 13.2) -----------------------------------

    def query_holdings(self, filters: HoldingFilters | None = None) -> list[Holding]:
        """Return stored HOLDINGS rows matching ``filters`` (all when ``None``)."""
        with self._read_session("query_holdings") as session:
            query = session.query(Holding)
            if filters is not None:
                if filters.source is not None:
                    query = query.filter(Holding.source == _source_value(filters.source))
                if filters.entity is not None:
                    query = query.filter(Holding.entity == filters.entity)
                if filters.stock_id is not None:
                    query = query.filter(Holding.stock_id == filters.stock_id)
                if filters.reporting_period is not None:
                    query = query.filter(
                        Holding.reporting_period == filters.reporting_period
                    )
            rows = query.all()
            session.expunge_all()
            return rows

    def query_deals(self, filters: DealFilters | None = None) -> list[BulkDeal]:
        """Return stored BULK_DEALS rows matching ``filters`` (all when ``None``)."""
        with self._read_session("query_deals") as session:
            query = session.query(BulkDeal)
            if filters is not None:
                if filters.source is not None:
                    query = query.filter(BulkDeal.source == _source_value(filters.source))
                if filters.entity is not None:
                    query = query.filter(BulkDeal.entity == filters.entity)
                if filters.stock_id is not None:
                    query = query.filter(BulkDeal.stock_id == filters.stock_id)
                if filters.deal_type is not None:
                    query = query.filter(BulkDeal.deal_type == filters.deal_type)
                if filters.deal_date is not None:
                    query = query.filter(BulkDeal.deal_date == filters.deal_date)
            rows = query.all()
            session.expunge_all()
            return rows

    def query_funds(self, filters: FundFilters | None = None) -> list[MutualFundHolding]:
        """Return stored MUTUAL_FUND_HOLDINGS rows matching ``filters``."""
        with self._read_session("query_funds") as session:
            query = session.query(MutualFundHolding)
            if filters is not None:
                if filters.fund_name is not None:
                    query = query.filter(MutualFundHolding.fund_name == filters.fund_name)
                if filters.stock_id is not None:
                    query = query.filter(MutualFundHolding.stock_id == filters.stock_id)
                if filters.reporting_period is not None:
                    query = query.filter(
                        MutualFundHolding.reporting_period == filters.reporting_period
                    )
            rows = query.all()
            session.expunge_all()
            return rows

    # --- Enrichment (Requirement 8.1) ---------------------------------------

    def attach_enrichment(self, stock_id: str, data: EnrichmentData) -> None:
        """Associate Yahoo Finance enrichment with ``stock_id`` (Requirement 8.1).

        Creates the STOCKS row if it does not exist, then updates the industry,
        enrichment payload, Yahoo symbol, and enrichment status. Only provided
        (non-``None``) attributes are written, so a partial update never erases
        existing values.
        """
        with self._write_session("attach_enrichment") as session:
            stock = session.get(Stock, stock_id)
            if stock is None:
                stock = Stock(stock_id=stock_id)
                session.add(stock)
            if data.industry is not None:
                stock.industry = data.industry
            if data.enrichment_data is not None:
                stock.enrichment_data = dict(data.enrichment_data)
            if data.enrichment_status is not None:
                stock.enrichment_status = data.enrichment_status
            if data.yahoo_symbol is not None:
                stock.yahoo_symbol = data.yahoo_symbol


__all__ = [
    "DataStore",
    "RetentionError",
    "RetentionFailure",
    "HoldingFilters",
    "DealFilters",
    "FundFilters",
    "EnrichmentData",
]
