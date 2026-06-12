"""Tests for mutual fund monthly extraction and loading.

Uses stub page objects (no browser/network) and an in-memory SQLite DB.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tracker.scraper.mutual_fund import MFHoldingRow, extract_mf_holdings_from_page
from tracker.pipeline.load import load_mf_monthly, LoadStats
from tracker.store.tables import Base, MutualFundMonthly, Stock


# ---------------------------------------------------------------------------
# Fake page stub
# ---------------------------------------------------------------------------

class FakePage:
    """Stub mimicking Playwright Page.evaluate() for MF table extraction."""

    def __init__(self, table_data: dict | None):
        self._data = table_data

    def evaluate(self, expr):
        """Return canned table data regardless of the JS expression."""
        return self._data


# ---------------------------------------------------------------------------
# Sample data matching the live DOM structure
# ---------------------------------------------------------------------------

SAMPLE_HEADERS = [
    "MF",
    "May-2026",
    "Apr-2026",
    "AUM (Cr)",
    "AUM %",
    "Shares Held",
    "Month Change",
    "Month Change %",
]

SAMPLE_ROWS = [
    [
        "ICICI Pru Multicap",
        "4,833.79",
        "4,500.00",
        "64,922,283",
        "5.74%",
        "13,682,715",
        "1,200,000",
        "26.70%",
    ],
    [
        "SBI Blue Chip",
        "2,100.50",
        "2,000.00",
        "32,500,000",
        "3.20%",
        "8,500,000",
        "500,000",
        "12.50%",
    ],
]


# ---------------------------------------------------------------------------
# Extraction tests
# ---------------------------------------------------------------------------


class TestExtractMFHoldings:
    """Tests for extract_mf_holdings_from_page."""

    def test_basic_extraction(self):
        """Correctly extracts fund_name, month, and numeric fields."""
        page = FakePage({"headers": SAMPLE_HEADERS, "rows": SAMPLE_ROWS})
        rows = extract_mf_holdings_from_page(page, stock_id="HDFCBANK", ticker="HDFCBANK")

        assert len(rows) == 2

        row0 = rows[0]
        assert row0.fund_name == "ICICI Pru Multicap"
        assert row0.stock_id == "HDFCBANK"
        assert row0.ticker == "HDFCBANK"
        assert row0.month == "2026-05"  # latest month header
        assert row0.aum_cr == 64922283.0
        assert row0.aum_pct == 5.74
        assert row0.shares_held == 13682715.0
        assert row0.month_change_pct == 26.70

    def test_second_row(self):
        """Second row is also correctly parsed."""
        page = FakePage({"headers": SAMPLE_HEADERS, "rows": SAMPLE_ROWS})
        rows = extract_mf_holdings_from_page(page, stock_id="HDFCBANK", ticker="HDFCBANK")

        row1 = rows[1]
        assert row1.fund_name == "SBI Blue Chip"
        assert row1.month == "2026-05"
        assert row1.aum_pct == 3.20
        assert row1.month_change_pct == 12.50

    def test_ticker_none(self):
        """Works when ticker is None."""
        page = FakePage({"headers": SAMPLE_HEADERS, "rows": SAMPLE_ROWS})
        rows = extract_mf_holdings_from_page(page, stock_id="HDFCBANK", ticker=None)

        assert rows[0].ticker is None

    def test_empty_table(self):
        """Returns empty list when table has no rows."""
        page = FakePage({"headers": SAMPLE_HEADERS, "rows": []})
        rows = extract_mf_holdings_from_page(page, stock_id="X", ticker="X")
        assert rows == []

    def test_null_extracted(self):
        """Returns empty list when page.evaluate returns None."""
        page = FakePage(None)
        rows = extract_mf_holdings_from_page(page, stock_id="X", ticker="X")
        assert rows == []

    def test_no_month_headers(self):
        """Returns empty list when no month-year pattern found in headers."""
        page = FakePage({
            "headers": ["MF", "Col A", "Col B"],
            "rows": [["Fund X", "100", "200"]],
        })
        rows = extract_mf_holdings_from_page(page, stock_id="X", ticker="X")
        assert rows == []

    def test_dash_values_parsed_as_none(self):
        """Dash/NA values parse to None."""
        page = FakePage({
            "headers": SAMPLE_HEADERS,
            "rows": [["Fund Z", "-", "--", "NA", "N/A", "-", "-", "-"]],
        })
        rows = extract_mf_holdings_from_page(page, stock_id="X", ticker="X")
        assert len(rows) == 1
        assert rows[0].aum_cr is None
        assert rows[0].aum_pct is None
        assert rows[0].shares_held is None
        assert rows[0].month_change_pct is None


# ---------------------------------------------------------------------------
# Load tests
# ---------------------------------------------------------------------------


@pytest.fixture
def engine():
    """In-memory SQLite engine with tables created."""
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    return eng


class TestLoadMFMonthly:
    """Tests for load_mf_monthly."""

    def test_insert(self, engine):
        """Inserts new rows correctly."""
        rows = [
            MFHoldingRow(
                fund_name="ICICI Pru Multicap",
                stock_id="HDFCBANK",
                ticker="HDFCBANK",
                month="2026-05",
                aum_cr=4833.79,
                aum_pct=5.74,
                shares_held=64922283.0,
                month_change_pct=26.70,
            ),
            MFHoldingRow(
                fund_name="SBI Blue Chip",
                stock_id="HDFCBANK",
                ticker="HDFCBANK",
                month="2026-05",
                aum_cr=2100.50,
                aum_pct=3.20,
                shares_held=8500000.0,
                month_change_pct=12.50,
            ),
        ]
        stats = load_mf_monthly(rows, engine)
        assert stats.inserted == 2
        assert stats.updated == 0
        assert stats.total == 2

        # Verify DB state
        with Session(engine) as session:
            all_rows = session.query(MutualFundMonthly).all()
            assert len(all_rows) == 2
            # Stock was created
            stock = session.get(Stock, "HDFCBANK")
            assert stock is not None
            assert stock.ticker == "HDFCBANK"

    def test_upsert_no_duplicates(self, engine):
        """Re-inserting same natural key updates instead of duplicating."""
        row = MFHoldingRow(
            fund_name="ICICI Pru Multicap",
            stock_id="HDFCBANK",
            ticker="HDFCBANK",
            month="2026-05",
            aum_cr=4833.79,
            aum_pct=5.74,
            shares_held=64922283.0,
            month_change_pct=26.70,
        )

        stats1 = load_mf_monthly([row], engine)
        assert stats1.inserted == 1
        assert stats1.updated == 0

        # Update with new values
        row_updated = MFHoldingRow(
            fund_name="ICICI Pru Multicap",
            stock_id="HDFCBANK",
            ticker="HDFCBANK",
            month="2026-05",
            aum_cr=5000.00,
            aum_pct=6.00,
            shares_held=70000000.0,
            month_change_pct=30.00,
        )
        stats2 = load_mf_monthly([row_updated], engine)
        assert stats2.inserted == 0
        assert stats2.updated == 1

        # Verify only one row exists with updated values
        with Session(engine) as session:
            all_rows = session.query(MutualFundMonthly).all()
            assert len(all_rows) == 1
            assert all_rows[0].aum_cr == 5000.00
            assert all_rows[0].aum_pct == 6.00

    def test_different_months_not_duplicated(self, engine):
        """Same fund+stock but different months are separate rows."""
        rows = [
            MFHoldingRow(
                fund_name="ICICI Pru Multicap",
                stock_id="HDFCBANK",
                ticker="HDFCBANK",
                month="2026-05",
                aum_cr=5000.0,
                aum_pct=5.0,
                shares_held=100000.0,
                month_change_pct=10.0,
            ),
            MFHoldingRow(
                fund_name="ICICI Pru Multicap",
                stock_id="HDFCBANK",
                ticker="HDFCBANK",
                month="2026-04",
                aum_cr=4800.0,
                aum_pct=4.8,
                shares_held=95000.0,
                month_change_pct=8.0,
            ),
        ]
        stats = load_mf_monthly(rows, engine)
        assert stats.inserted == 2
        assert stats.total == 2

        with Session(engine) as session:
            assert session.query(MutualFundMonthly).count() == 2

    def test_empty_list(self, engine):
        """Loading an empty list does nothing."""
        stats = load_mf_monthly([], engine)
        assert stats.inserted == 0
        assert stats.updated == 0
        assert stats.total == 0
