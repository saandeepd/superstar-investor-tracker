"""Unit tests for SchemaManager against real-world Trendlyne column layouts (task 5.6).

These complement the focused alias/marker tests in ``test_schema_manager.py`` by
exercising the Schema_Manager with fixtures that resemble the *actual* column
layouts Trendlyne publishes for superstar holdings, bulk/block deals, and mutual
fund holdings (realistic header names, mixed core and non-core columns), and by
walking a multi-run column-rename-and-drop scenario.

They assert the three dynamic-schema guarantees of Requirement 7:

* 7.1 - every source column is preserved in ``extra_columns``, including columns
  that have no core-field mapping (e.g. "Holding Value (Cr)", "% of AUM").
* 7.2 - a previously-seen column absent from a later record is persisted with an
  explicit ``None`` missing-value marker, regardless of which column is absent.
* 7.3 - the original source column name is preserved exactly (verbatim spelling,
  spacing, casing, and punctuation), with core fields still normalizing from
  these realistic headers.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime

import pytest

from tracker.models import NormalizedRecord, RawRecord, SourceType
from tracker.schema import SchemaManager


@pytest.fixture
def manager() -> SchemaManager:
    return SchemaManager()


# --- Realistic fixtures (resemble live Trendlyne table headers) -------------


def _superstar_holding_layout() -> "OrderedDict[str, str | None]":
    """A realistic individual-superstar holdings row layout."""
    return OrderedDict(
        [
            ("Stock Name", "Titan Company Ltd."),
            ("Current Price Rs.", "3,512.40"),
            ("Holding Qty", "36,500,000"),
            ("Holding Value (Cr)", "12,820.30"),
            ("Change in Shares", "0"),
            ("% Portfolio", "10.84"),
            ("Quarter", "Mar 2024"),
        ]
    )


def _bulk_block_deal_layout() -> "OrderedDict[str, str | None]":
    """A realistic bulk/block deals row layout."""
    return OrderedDict(
        [
            ("Deal Date", "02 May 2024"),
            ("Stock Name", "Tata Consultancy Services"),
            ("Client Name", "Government Pension Fund Global"),
            ("Buy/Sell", "BUY"),
            ("Traded Qty", "1,25,000"),
            ("Trade Price", "₹3,845.75"),
            ("Exchange", "NSE"),
        ]
    )


def _mutual_fund_layout() -> "OrderedDict[str, str | None]":
    """A realistic mutual-fund holdings row layout."""
    return OrderedDict(
        [
            ("Stock Name", "ICICI Bank Ltd."),
            ("Holding Qty", "18,200,000"),
            ("Holding Value (Cr)", "2,015.60"),
            ("Change in Shares", "-450000"),
            ("% of AUM", "6.42"),
            ("Month", "March 2024"),
        ]
    )


# --- Superstar holdings -----------------------------------------------------


def test_superstar_holding_realworld_layout_preserves_all_columns(manager):
    columns = _superstar_holding_layout()
    raw = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="Rakesh Jhunjhunwala",
        columns=columns,
        scraped_at=datetime(2024, 5, 11, 8, 30, 0),
    )
    rec = manager.normalize(raw)

    assert isinstance(rec, NormalizedRecord)
    # 7.3: core fields normalize correctly from realistic headers
    assert rec.entity == "Rakesh Jhunjhunwala"
    assert rec.stock_id == "Titan Company Ltd."
    assert rec.reporting_period == "2024-03"  # "Mar 2024" -> canonical month key

    # 7.1 + 7.3: every source column preserved verbatim, including the ones
    # with no core-field mapping.
    assert rec.extra_columns == dict(columns)
    for original_name in columns:
        assert original_name in rec.extra_columns
    assert rec.extra_columns["Current Price Rs."] == "3,512.40"
    assert rec.extra_columns["Holding Value (Cr)"] == "12,820.30"
    assert rec.extra_columns["% Portfolio"] == "10.84"
    assert rec.extra_columns["Change in Shares"] == "0"


def test_superstar_holding_has_no_deal_fields(manager):
    raw = RawRecord(
        source=SourceType.INSTITUTIONAL,
        entity="Life Insurance Corporation",
        columns=_superstar_holding_layout(),
    )
    rec = manager.normalize(raw)
    assert rec.deal_type is None
    assert rec.quantity is None
    assert rec.price is None
    assert rec.deal_date is None


# --- Bulk / block deals -----------------------------------------------------


def test_bulk_block_realworld_layout_normalizes_core_and_preserves_columns(manager):
    columns = _bulk_block_deal_layout()
    raw = RawRecord(
        source=SourceType.BULK_BLOCK,
        entity="Government Pension Fund Global",
        columns=columns,
        scraped_at=datetime(2024, 5, 2, 18, 0, 0),
    )
    rec = manager.normalize(raw)

    # 7.3 / core normalization from realistic deal headers
    assert rec.stock_id == "Tata Consultancy Services"
    assert rec.entity == "Government Pension Fund Global"
    assert rec.deal_type == "BUY"
    assert rec.quantity == 125000.0  # "1,25,000" Indian grouping
    assert rec.price == 3845.75
    assert rec.deal_date == date(2024, 5, 2)
    assert rec.reporting_period is None

    # 7.1: every column preserved, including the non-core "Exchange" column.
    assert rec.extra_columns == dict(columns)
    assert rec.extra_columns["Exchange"] == "NSE"
    assert rec.extra_columns["Trade Price"] == "₹3,845.75"


# --- Mutual funds -----------------------------------------------------------


def test_mutual_fund_realworld_layout_normalizes_and_preserves_columns(manager):
    columns = _mutual_fund_layout()
    raw = RawRecord(
        source=SourceType.MUTUAL_FUND,
        entity="HDFC Flexi Cap Fund",
        columns=columns,
    )
    rec = manager.normalize(raw)

    assert rec.entity == "HDFC Flexi Cap Fund"
    assert rec.stock_id == "ICICI Bank Ltd."
    assert rec.reporting_period == "2024-03"

    # 7.1: holding-change has no dedicated core field but is preserved by name,
    # alongside every other column including non-core "% of AUM".
    assert rec.extra_columns == dict(columns)
    assert rec.extra_columns["Change in Shares"] == "-450000"
    assert rec.extra_columns["% of AUM"] == "6.42"
    assert rec.extra_columns["Holding Value (Cr)"] == "2,015.60"


# --- Column rename + drop across runs ---------------------------------------


def test_column_rename_and_drop_across_runs(manager):
    """Real-world drift: between runs a column is renamed and another dropped.

    Run 1 establishes the seen-columns registry. Run 2 renames "Holding Qty" ->
    "Qty Held" and drops "Change in Shares" entirely.

    Expected (Requirement 7):
      * the renamed column is stored under its NEW name with the new value (7.1);
      * the OLD name ("Holding Qty") is re-inserted with a ``None`` marker, since
        it was previously seen but is now absent (7.2, 7.3);
      * the dropped, previously-seen column ("Change in Shares") also carries a
        ``None`` marker (7.2);
      * columns still present keep their exact original names and values (7.3).
    """
    run1 = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="Rakesh Jhunjhunwala",
        columns=OrderedDict(
            [
                ("Stock Name", "Titan Company Ltd."),
                ("Holding Qty", "36,500,000"),
                ("Holding Value (Cr)", "12,820.30"),
                ("Change in Shares", "0"),
                ("Quarter", "Mar 2024"),
            ]
        ),
    )
    rec1 = manager.normalize(run1)
    # baseline: run 1 preserves everything, no markers yet
    assert rec1.extra_columns == dict(run1.columns)
    assert manager.seen_columns(SourceType.INDIVIDUAL) == [
        "Stock Name",
        "Holding Qty",
        "Holding Value (Cr)",
        "Change in Shares",
        "Quarter",
    ]

    # Run 2: "Holding Qty" renamed to "Qty Held"; "Change in Shares" dropped.
    run2 = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="Rakesh Jhunjhunwala",
        columns=OrderedDict(
            [
                ("Stock Name", "Titan Company Ltd."),
                ("Qty Held", "37,100,000"),
                ("Holding Value (Cr)", "13,005.10"),
                ("Quarter", "Jun 2024"),
            ]
        ),
    )
    rec2 = manager.normalize(run2)

    # 7.1: renamed column stored under its new name with the new value.
    assert rec2.extra_columns["Qty Held"] == "37,100,000"
    # 7.3: still-present columns keep exact names and updated values.
    assert rec2.extra_columns["Stock Name"] == "Titan Company Ltd."
    assert rec2.extra_columns["Holding Value (Cr)"] == "13,005.10"
    assert rec2.extra_columns["Quarter"] == "Jun 2024"
    # 7.2: the old (renamed-away) name carries a None marker.
    assert "Holding Qty" in rec2.extra_columns
    assert rec2.extra_columns["Holding Qty"] is None
    # 7.2: the dropped previously-seen column carries a None marker.
    assert "Change in Shares" in rec2.extra_columns
    assert rec2.extra_columns["Change in Shares"] is None
    # core fields still normalize after the drift.
    assert rec2.stock_id == "Titan Company Ltd."
    assert rec2.reporting_period == "2024-06"  # "Jun 2024" -> canonical month key

    # registry now remembers both the old and new column names.
    assert "Holding Qty" in manager.seen_columns(SourceType.INDIVIDUAL)
    assert "Qty Held" in manager.seen_columns(SourceType.INDIVIDUAL)


def test_dropped_column_keeps_marker_on_subsequent_runs(manager):
    """A column dropped once stays marked None on every later record that omits it."""
    manager.normalize(
        RawRecord(
            source=SourceType.MUTUAL_FUND,
            entity="SBI Bluechip Fund",
            columns=OrderedDict(
                [
                    ("Stock Name", "Infosys Ltd."),
                    ("Holding Qty", "5,000,000"),
                    ("% of AUM", "3.10"),
                    ("Month", "Jan 2024"),
                ]
            ),
        )
    )
    # later run permanently drops "% of AUM"
    rec = manager.normalize(
        RawRecord(
            source=SourceType.MUTUAL_FUND,
            entity="SBI Bluechip Fund",
            columns=OrderedDict(
                [
                    ("Stock Name", "Infosys Ltd."),
                    ("Holding Qty", "5,250,000"),
                    ("Month", "Feb 2024"),
                ]
            ),
        )
    )
    assert rec.extra_columns["% of AUM"] is None
    assert rec.extra_columns["Holding Qty"] == "5,250,000"
    assert rec.reporting_period == "2024-02"
