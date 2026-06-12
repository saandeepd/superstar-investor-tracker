"""Unit tests for Data_Store retention/IO failure handling (task 4.5).

These tests exercise Requirement 6.4:

    IF historical data retention cannot be guaranteed, THEN THE Tracker_System
    SHALL allow collection and analysis operations to continue and SHALL report
    the retention failure to the user.

The :class:`~tracker.store.DataStore` wraps every database operation in
``_write_session`` / ``_read_session``, which translate a low-level
:class:`sqlalchemy.exc.SQLAlchemyError` into a *structured*
:class:`~tracker.store.RetentionError` carrying a
:class:`~tracker.store.RetentionFailure` (``operation``, ``message``,
``detail``). We assert that:

1. a write failure surfaces a structured ``RetentionError`` naming the failing
   operation (not a raw driver exception);
2. a read failure does the same;
3. callers can catch ``RetentionError`` and *continue* - after a failure a
   healthy store still persists and reads back data (record-and-continue).

Failure is simulated realistically by pointing the store's engine at an
un-writable database path. SQLite opens connections lazily, so the failure
occurs when the operation actually touches the database (matching a genuine
retention/IO failure) rather than at construction time.
"""

from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from tracker.models import NormalizedRecord, SourceType, UpsertOutcome
from tracker.store import (
    DataStore,
    HoldingFilters,
    RetentionError,
    RetentionFailure,
)


def _broken_engine():
    """Return an engine pointing at an un-writable path.

    The directory does not exist and cannot be created, so the first attempt to
    open a connection raises a :class:`SQLAlchemyError` (SQLite "unable to open
    database file"). This faithfully simulates a retention/IO failure.
    """
    return create_engine("sqlite:////nonexistent-dir/cannot/create/tracker.db")


def _sample_holding(stock_id: str = "INFY") -> NormalizedRecord:
    return NormalizedRecord(
        source=SourceType.INDIVIDUAL,
        entity="Investor A",
        stock_id=stock_id,
        reporting_period="2024-Q1",
        extra_columns={"Qty": "100"},
    )


def test_write_failure_surfaces_structured_retention_error():
    """A failed DB write raises a structured RetentionError, not a raw DB error."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))
        # Swap in a broken engine so the next write cannot reach the database.
        store._engine = _broken_engine()

        with pytest.raises(RetentionError) as excinfo:
            store.upsert_record(_sample_holding())

    error = excinfo.value
    # The structured report is surfaced (Requirement 6.4).
    assert isinstance(error.failure, RetentionFailure)
    assert error.failure.operation == "upsert_record"
    assert error.failure.message  # human-readable summary present
    assert error.failure.detail  # underlying DB error text carried through
    # The raw driver exception is preserved as the cause, not surfaced directly.
    assert isinstance(error.__cause__, SQLAlchemyError)


def test_read_failure_surfaces_structured_retention_error():
    """A failed DB read raises a structured RetentionError naming the operation."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))
        store._engine = _broken_engine()

        with pytest.raises(RetentionError) as excinfo:
            store.last_completion(SourceType.INDIVIDUAL)

    error = excinfo.value
    assert isinstance(error.failure, RetentionFailure)
    assert error.failure.operation == "last_completion"
    assert error.failure.message
    assert isinstance(error.__cause__, SQLAlchemyError)


def test_query_read_failure_reports_query_operation():
    """A failed query read is reported as a structured retention failure."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))
        store._engine = _broken_engine()

        with pytest.raises(RetentionError) as excinfo:
            store.query_holdings()

    assert excinfo.value.failure.operation == "query_holdings"


def test_operations_continue_after_retention_failure():
    """Callers can catch a RetentionError and keep operating (record-and-continue).

    Demonstrates Requirement 6.4: a retention failure is reported but does not
    abort the workflow - subsequent valid operations on a healthy store still
    succeed.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        healthy_path = str(Path(tmpdir) / "tracker.db")
        store = DataStore(healthy_path)

        # A first successful operation against the healthy store.
        assert store.upsert_record(_sample_holding("TCS")) is UpsertOutcome.INSERTED

        # Now a transient retention/IO failure occurs.
        good_engine = store._engine
        store._engine = _broken_engine()

        retention_failures: list[RetentionFailure] = []
        try:
            store.upsert_record(_sample_holding("WIPRO"))
        except RetentionError as exc:
            # The caller records the failure and continues rather than aborting.
            retention_failures.append(exc.failure)

        assert len(retention_failures) == 1
        assert retention_failures[0].operation == "upsert_record"

        # Operations continue: restore the healthy engine and keep working.
        store._engine = good_engine
        assert store.upsert_record(_sample_holding("HDFC")) is UpsertOutcome.INSERTED

        store.record_completion(
            SourceType.INDIVIDUAL, "2024-Q1", datetime.now(timezone.utc)
        )
        assert store.last_completion(SourceType.INDIVIDUAL) is not None

        # The records written before and after the failure are both retained;
        # the record that failed to persist is absent (no partial corruption).
        rows = store.query_holdings(HoldingFilters(entity="Investor A"))
        stored_stocks = {row.stock_id for row in rows}
        assert stored_stocks == {"TCS", "HDFC"}


def test_healthy_store_unaffected_by_separate_failed_store():
    """A retention failure in one store does not affect an independent store."""
    with tempfile.TemporaryDirectory() as tmpdir:
        healthy = DataStore(str(Path(tmpdir) / "healthy.db"))
        healthy.upsert_record(_sample_holding("SBIN"))

        failing = DataStore(str(Path(tmpdir) / "other.db"))
        failing._engine = _broken_engine()
        with pytest.raises(RetentionError):
            failing.upsert_record(_sample_holding("RELIANCE"))

        # The healthy store continues to serve reads unaffected.
        rows = healthy.query_holdings(HoldingFilters(entity="Investor A"))
        assert {row.stock_id for row in rows} == {"SBIN"}
