"""Tests for the pipeline Load stage.

Uses a fresh temp SQLite DB per test (init_db on tmp_path). No yfinance or
network calls — uses FakePriceProvider from the test_pipeline pattern.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy.orm import Session

from tracker.analysis.returns import INVESTABLE_LAG_DAYS
from tracker.pipeline.load import LoadStats, ensure_stock, load_positions, load_timeseries
from tracker.pipeline.stages import (
    EnrichedPosition,
    TimeseriesRow,
    run_pipeline,
)
from tracker.scraper.superstar import HoldingSeries, QuarterHolding
from tracker.store.database import init_db
from tracker.store.tables import HoldingsTimeseries, Position, Stock


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------
class FakePriceProvider:
    """A dict-backed stub implementing the PriceProvider protocol."""

    def __init__(self, on_or_after=None, current=None):
        self._on_or_after: dict[str, dict[date, float]] = on_or_after or {}
        self._current: dict[str, float] = current or {}

    def get_price_on_or_after(self, ticker_ns: str, target: date):
        per_ticker = self._on_or_after.get(ticker_ns, {})
        if target in per_ticker:
            return per_ticker[target]
        candidates = sorted(d for d in per_ticker if d >= target)
        return per_ticker[candidates[0]] if candidates else None

    def get_current_price(self, ticker_ns: str):
        return self._current.get(ticker_ns)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _q(key: str, year: int, month: int, day: int, pct):
    return QuarterHolding(
        quarter_key=key, quarter_end=date(year, month, day), holding_pct=pct
    )


def _series(
    ticker, series, *, name="Acme Ltd", exchange_hint="NS", value=100.0, qty=1000.0, change=0.0
):
    return HoldingSeries(
        stock_name=name,
        ticker=ticker,
        exchange_hint=exchange_hint,
        holding_value_cr=value,
        qty_held=qty,
        latest_change_pct=change,
        series=series,
    )


Q1_END = date(2024, 3, 31)
Q1_INVESTABLE = Q1_END + timedelta(days=INVESTABLE_LAG_DAYS)


@pytest.fixture
def db_engine(tmp_path):
    """Create a fresh SQLite DB in tmp_path."""
    return init_db(tmp_path / "test.db")


# ===========================================================================
# load_timeseries tests
# ===========================================================================
class TestLoadTimeseries:
    def test_inserts_new_rows(self, db_engine):
        rows = [
            TimeseriesRow(
                investor="Bull",
                category="individual",
                stock_name="Acme Ltd",
                ticker="ACME",
                quarter_key="2024-12",
                holding_pct=6.0,
                qty=1000.0,
                value_cr=100.0,
            ),
            TimeseriesRow(
                investor="Bull",
                category="individual",
                stock_name="Acme Ltd",
                ticker="ACME",
                quarter_key="2024-09",
                holding_pct=5.0,
                qty=1000.0,
                value_cr=100.0,
            ),
        ]
        stats = load_timeseries(rows, db_engine)

        assert stats.inserted == 2
        assert stats.updated == 0
        assert stats.total == 2

        # Verify rows are queryable
        with Session(db_engine) as session:
            all_rows = session.query(HoldingsTimeseries).all()
            assert len(all_rows) == 2
            quarters = {r.quarter for r in all_rows}
            assert quarters == {"2024-12", "2024-09"}

    def test_upsert_updates_existing_rows(self, db_engine):
        row = TimeseriesRow(
            investor="Bull",
            category="individual",
            stock_name="Acme Ltd",
            ticker="ACME",
            quarter_key="2024-12",
            holding_pct=6.0,
            qty=1000.0,
            value_cr=100.0,
        )
        load_timeseries([row], db_engine)

        # Update holding_pct
        row_updated = TimeseriesRow(
            investor="Bull",
            category="individual",
            stock_name="Acme Ltd",
            ticker="ACME",
            quarter_key="2024-12",
            holding_pct=7.5,
            qty=2000.0,
            value_cr=200.0,
        )
        stats = load_timeseries([row_updated], db_engine)

        assert stats.inserted == 0
        assert stats.updated == 1
        assert stats.total == 1

        # Verify updated values
        with Session(db_engine) as session:
            all_rows = session.query(HoldingsTimeseries).all()
            assert len(all_rows) == 1
            assert all_rows[0].holding_pct == 7.5
            assert all_rows[0].qty == 2000.0
            assert all_rows[0].value_cr == 200.0

    def test_natural_key_no_duplicates(self, db_engine):
        """Same natural key loaded twice should not create duplicates."""
        row = TimeseriesRow(
            investor="Bull",
            category="individual",
            stock_name="Acme Ltd",
            ticker="ACME",
            quarter_key="2024-12",
            holding_pct=6.0,
            qty=1000.0,
            value_cr=100.0,
        )
        load_timeseries([row], db_engine)
        load_timeseries([row], db_engine)

        with Session(db_engine) as session:
            count = session.query(HoldingsTimeseries).count()
            assert count == 1


# ===========================================================================
# load_positions tests
# ===========================================================================
class TestLoadPositions:
    def test_inserts_and_upserts(self, db_engine):
        pos = EnrichedPosition(
            investor="Bull",
            category="individual",
            stock_name="Acme Ltd",
            ticker="ACME",
            yahoo_symbol="ACME.NS",
            status="ACTIVE",
            entry_quarter_key="2024-03",
            entry_price=100.0,
            exit_price=150.0,
            total_return_pct=50.0,
            cagr_pct=40.0,
            holding_days=300,
            latest_holding_pct=6.0,
            holding_value_cr=100.0,
            conviction_count=3,
            evaluable=True,
        )
        stats = load_positions([pos], db_engine)
        assert stats.inserted == 1
        assert stats.updated == 0

        # Upsert with changed fields
        pos_updated = EnrichedPosition(
            investor="Bull",
            category="individual",
            stock_name="Acme Ltd",
            ticker="ACME",
            yahoo_symbol="ACME.NS",
            status="ACTIVE",
            entry_quarter_key="2024-03",
            entry_price=100.0,
            exit_price=200.0,
            total_return_pct=100.0,
            cagr_pct=80.0,
            holding_days=400,
            latest_holding_pct=7.0,
            holding_value_cr=150.0,
            conviction_count=5,
            evaluable=True,
        )
        stats2 = load_positions([pos_updated], db_engine)
        assert stats2.inserted == 0
        assert stats2.updated == 1

        with Session(db_engine) as session:
            all_pos = session.query(Position).all()
            assert len(all_pos) == 1
            assert all_pos[0].exit_price == 200.0
            assert all_pos[0].conviction_count == 5

    def test_unpriced_positions_are_loaded(self, db_engine):
        """Unpriced positions (evaluable=False) should NOT be dropped."""
        pos = EnrichedPosition(
            investor="Bull",
            category="individual",
            stock_name="Gone Ltd",
            ticker="GONE",
            yahoo_symbol="GONE.NS",
            status=None,
            entry_quarter_key="2024-03",
            entry_price=None,
            exit_price=None,
            total_return_pct=None,
            cagr_pct=None,
            holding_days=None,
            latest_holding_pct=6.0,
            holding_value_cr=100.0,
            conviction_count=1,
            evaluable=False,
        )
        stats = load_positions([pos], db_engine)
        assert stats.inserted == 1
        assert stats.total == 1

        with Session(db_engine) as session:
            loaded = session.query(Position).one()
            assert loaded.evaluable is False
            assert loaded.status is None
            assert loaded.entry_price is None

    def test_conviction_count_persists(self, db_engine):
        pos = EnrichedPosition(
            investor="Bull",
            category="individual",
            stock_name="Acme Ltd",
            ticker="ACME",
            yahoo_symbol="ACME.NS",
            status="ACTIVE",
            entry_quarter_key="2024-03",
            entry_price=100.0,
            exit_price=150.0,
            total_return_pct=50.0,
            cagr_pct=40.0,
            holding_days=300,
            latest_holding_pct=6.0,
            holding_value_cr=100.0,
            conviction_count=7,
            evaluable=True,
        )
        load_positions([pos], db_engine)

        with Session(db_engine) as session:
            loaded = session.query(Position).one()
            assert loaded.conviction_count == 7


# ===========================================================================
# ensure_stock tests
# ===========================================================================
class TestEnsureStock:
    def test_creates_new_stock_when_absent(self, db_engine):
        ensure_stock("Acme Ltd", "ACME", "ACME.NS", db_engine)

        with Session(db_engine) as session:
            stock = session.get(Stock, "Acme Ltd")
            assert stock is not None
            assert stock.ticker == "ACME"
            assert stock.yahoo_symbol == "ACME.NS"

    def test_updates_ticker_and_yahoo_symbol_when_exists(self, db_engine):
        # Create stock with no ticker/yahoo_symbol
        ensure_stock("Acme Ltd", None, None, db_engine)

        with Session(db_engine) as session:
            stock = session.get(Stock, "Acme Ltd")
            assert stock.ticker is None
            assert stock.yahoo_symbol is None

        # Update
        ensure_stock("Acme Ltd", "ACME", "ACME.NS", db_engine)

        with Session(db_engine) as session:
            stock = session.get(Stock, "Acme Ltd")
            assert stock.ticker == "ACME"
            assert stock.yahoo_symbol == "ACME.NS"

    def test_does_not_clear_existing_values_with_none(self, db_engine):
        ensure_stock("Acme Ltd", "ACME", "ACME.NS", db_engine)
        # Call with None — should not overwrite
        ensure_stock("Acme Ltd", None, None, db_engine)

        with Session(db_engine) as session:
            stock = session.get(Stock, "Acme Ltd")
            assert stock.ticker == "ACME"
            assert stock.yahoo_symbol == "ACME.NS"


# ===========================================================================
# run_pipeline with load_to_db
# ===========================================================================
class TestRunPipelineWithLoad:
    def test_writes_to_both_tables_and_logs(self, db_engine):
        winner = _series(
            "WIN",
            [
                _q("2024-12", 2024, 12, 31, 6.0),
                _q("2024-03", 2024, 3, 31, 4.0),
            ],
            name="Winner Ltd",
        )
        unpriced = _series(
            "GONE",
            [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
            name="Unpriced Ltd",
        )
        provider = FakePriceProvider(
            on_or_after={"WIN.NS": {Q1_INVESTABLE: 100.0}},
            current={"WIN.NS": 150.0},
        )

        result = run_pipeline(
            "Bull", "individual", [winner, unpriced], provider, load_to_db=db_engine
        )

        # Check load_stats populated
        assert result.load_stats is not None
        assert result.load_stats.total > 0
        assert result.load_stats.inserted > 0

        # Check stage_log includes load line
        load_lines = [l for l in result.stage_log if l.startswith("load:")]
        assert len(load_lines) == 1
        assert "inserted" in load_lines[0]
        assert "updated" in load_lines[0]
        assert "total" in load_lines[0]

        # Verify data in DB
        with Session(db_engine) as session:
            ts_count = session.query(HoldingsTimeseries).count()
            pos_count = session.query(Position).count()
            assert ts_count == 4  # 2 stocks x 2 quarters each
            assert pos_count == 2  # winner + unpriced
