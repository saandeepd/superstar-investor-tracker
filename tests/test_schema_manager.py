"""Unit tests for SchemaManager core-field normalization (task 5.1).

These cover per-source alias resolution for holdings, bulk/block deals, and
mutual fund records, plus the numeric/date/period parsing helpers. Property
tests for normalization live separately (tasks 5.3-5.5).
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime

import pytest

from tracker.models import NormalizedRecord, RawRecord, SourceType
from tracker.schema import (
    SchemaManager,
    canonicalize_period,
    parse_date,
    parse_number,
)


@pytest.fixture
def manager() -> SchemaManager:
    return SchemaManager()


# --- Holdings ---------------------------------------------------------------


def test_normalize_individual_holding_core_fields(manager):
    raw = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="Rakesh Jhunjhunwala",
        columns=OrderedDict(
            [("Company", "Titan Company"), ("Quarter", "Q1 2024"), ("Holding %", "5.1")]
        ),
        scraped_at=datetime(2024, 5, 1, 9, 0, 0),
    )
    rec = manager.normalize(raw)
    assert isinstance(rec, NormalizedRecord)
    assert rec.source is SourceType.INDIVIDUAL
    assert rec.entity == "Rakesh Jhunjhunwala"
    assert rec.stock_id == "Titan Company"
    assert rec.reporting_period == "2024-Q1"
    # holdings carry no deal fields
    assert rec.deal_type is None
    assert rec.quantity is None
    assert rec.scraped_at == datetime(2024, 5, 1, 9, 0, 0)


def test_normalize_institutional_uses_symbol_and_period_aliases(manager):
    raw = RawRecord(
        source=SourceType.INSTITUTIONAL,
        entity="LIC",
        columns=OrderedDict([("Symbol", "INFY"), ("Period", "2024-03")]),
    )
    rec = manager.normalize(raw)
    assert rec.stock_id == "INFY"
    assert rec.reporting_period == "2024-03"


def test_normalize_falls_back_to_alias_entity_when_blank(manager):
    raw = RawRecord(
        source=SourceType.FII,
        entity="   ",
        columns=OrderedDict([("Investor Name", "Vanguard"), ("Stock", "HDFCBANK"),
                             ("Quarter", "2024-Q2")]),
    )
    rec = manager.normalize(raw)
    assert rec.entity == "Vanguard"
    assert rec.stock_id == "HDFCBANK"


def test_stock_id_alias_priority_prefers_earlier_alias(manager):
    # "stock" appears before "symbol" in the alias order, so it wins.
    raw = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="X",
        columns=OrderedDict([("Symbol", "INFY"), ("Stock", "Infosys Ltd"),
                             ("Quarter", "2024-Q1")]),
    )
    rec = manager.normalize(raw)
    assert rec.stock_id == "Infosys Ltd"


# --- Bulk / block deals -----------------------------------------------------


def test_normalize_bulk_block_deal_core_fields(manager):
    raw = RawRecord(
        source=SourceType.BULK_BLOCK,
        entity="Some Trader",
        columns=OrderedDict(
            [
                ("Stock", "TCS"),
                ("Client Name", "Some Trader"),
                ("Deal Type", "BUY"),
                ("Quantity", "1,200"),
                ("Trade Price", "₹3,500.50"),
                ("Date", "01 May 2024"),
            ]
        ),
    )
    rec = manager.normalize(raw)
    assert rec.stock_id == "TCS"
    assert rec.entity == "Some Trader"
    assert rec.deal_type == "BUY"
    assert rec.quantity == 1200.0
    assert rec.price == 3500.5
    assert rec.deal_date == date(2024, 5, 1)
    # deals have no reporting period
    assert rec.reporting_period is None


def test_normalize_deal_entity_from_client_alias_when_entity_blank(manager):
    raw = RawRecord(
        source=SourceType.BULK_BLOCK,
        entity="",
        columns=OrderedDict(
            [("Company", "RELIANCE"), ("Client", "Big Fund"), ("Type", "SELL"),
             ("Qty", "500"), ("Price", "2,800"), ("Deal Date", "2024-05-02")]
        ),
    )
    rec = manager.normalize(raw)
    assert rec.entity == "Big Fund"
    assert rec.deal_type == "SELL"
    assert rec.quantity == 500.0
    assert rec.price == 2800.0
    assert rec.deal_date == date(2024, 5, 2)


def test_normalize_deal_with_unparseable_numbers_yields_none(manager):
    raw = RawRecord(
        source=SourceType.BULK_BLOCK,
        entity="T",
        columns=OrderedDict([("Stock", "ABC"), ("Quantity", "-"), ("Price", "")]),
    )
    rec = manager.normalize(raw)
    assert rec.quantity is None
    assert rec.price is None


# --- Mutual funds -----------------------------------------------------------


def test_normalize_mutual_fund_core_fields(manager):
    raw = RawRecord(
        source=SourceType.MUTUAL_FUND,
        entity="HDFC Flexi Cap Fund",
        columns=OrderedDict(
            [("Stock Name", "ICICI Bank"), ("Holding Change", "1.25"),
             ("Month", "March 2024")]
        ),
    )
    rec = manager.normalize(raw)
    assert rec.entity == "HDFC Flexi Cap Fund"
    assert rec.stock_id == "ICICI Bank"
    assert rec.reporting_period == "2024-03"
    # holding-change has no dedicated core field; preserved by name in extras
    assert rec.extra_columns["Holding Change"] == "1.25"


def test_normalize_fund_entity_from_alias_when_blank(manager):
    raw = RawRecord(
        source=SourceType.MUTUAL_FUND,
        entity="",
        columns=OrderedDict([("Fund Name", "SBI Bluechip"), ("Company", "TCS"),
                             ("Change", "-0.5"), ("Period", "2024-02")]),
    )
    rec = manager.normalize(raw)
    assert rec.entity == "SBI Bluechip"
    assert rec.stock_id == "TCS"
    assert rec.reporting_period == "2024-02"


# --- Flexible passthrough & robustness --------------------------------------


def test_extra_columns_passthrough_preserves_all_source_columns(manager):
    columns = OrderedDict(
        [("Company", "INFY"), ("Quarter", "2024-Q1"), ("Brand New Col", "xyz"),
         ("Empty", None)]
    )
    raw = RawRecord(source=SourceType.INDIVIDUAL, entity="A", columns=columns)
    rec = manager.normalize(raw)
    assert rec.extra_columns == dict(columns)
    assert rec.extra_columns["Brand New Col"] == "xyz"
    assert rec.extra_columns["Empty"] is None


def test_tolerant_column_name_matching(manager):
    # "stock_name" should match the "stock name" alias despite punctuation.
    raw = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="A",
        columns=OrderedDict([("stock_name", "WIPRO"), ("REPORTING PERIOD", "2024-Q4")]),
    )
    rec = manager.normalize(raw)
    assert rec.stock_id == "WIPRO"
    assert rec.reporting_period == "2024-Q4"


def test_missing_core_columns_yield_empty_strings(manager):
    raw = RawRecord(source=SourceType.INDIVIDUAL, entity="A", columns=OrderedDict())
    rec = manager.normalize(raw)
    assert rec.stock_id == ""
    assert rec.reporting_period is None


# --- Parsing helpers --------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1,200", 1200.0),
        ("₹3,500.50", 3500.5),
        ("Rs. 100", 100.0),
        ("1.5%", 1.5),
        ("(500)", -500.0),
        ("-0.5", -0.5),
        ("", None),
        ("-", None),
        (None, None),
        ("abc", None),
    ],
)
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2024-05-01", date(2024, 5, 1)),
        ("01-05-2024", date(2024, 5, 1)),
        ("01/05/2024", date(2024, 5, 1)),
        ("01 May 2024", date(2024, 5, 1)),
        ("May 01, 2024", date(2024, 5, 1)),
        ("", None),
        ("not a date", None),
    ],
)
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2024-Q1", "2024-Q1"),
        ("Q1 2024", "2024-Q1"),
        ("Q3-2024", "2024-Q3"),
        ("2024-03", "2024-03"),
        ("March 2024", "2024-03"),
        ("Mar 2024", "2024-03"),
        ("03/2024", "2024-03"),
        ("", None),
        (None, None),
    ],
)
def test_canonicalize_period(raw, expected):
    assert canonicalize_period(raw) == expected


def test_canonicalize_period_preserves_unrecognized_value():
    assert canonicalize_period("FY2024") == "FY2024"


# --- Seen-columns registry & missing-value markers (task 5.2) ---------------


def test_register_columns_records_in_first_seen_order(manager):
    manager.register_columns(SourceType.INDIVIDUAL, ["Company", "Quarter"])
    manager.register_columns(SourceType.INDIVIDUAL, ["Quarter", "Holding %"])
    assert manager.seen_columns(SourceType.INDIVIDUAL) == [
        "Company",
        "Quarter",
        "Holding %",
    ]


def test_register_columns_is_per_source(manager):
    manager.register_columns(SourceType.INDIVIDUAL, ["Company"])
    manager.register_columns(SourceType.MUTUAL_FUND, ["Fund Name"])
    assert manager.seen_columns(SourceType.INDIVIDUAL) == ["Company"]
    assert manager.seen_columns(SourceType.MUTUAL_FUND) == ["Fund Name"]


def test_register_columns_dedupes_on_canonical_name_keeping_first_spelling(manager):
    manager.register_columns(SourceType.INDIVIDUAL, ["Stock Name"])
    manager.register_columns(SourceType.INDIVIDUAL, ["stock_name", "STOCKNAME"])
    assert manager.seen_columns(SourceType.INDIVIDUAL) == ["Stock Name"]


def test_apply_missing_markers_inserts_none_for_absent_seen_columns(manager):
    manager.register_columns(SourceType.INDIVIDUAL, ["Company", "Quarter", "Holding %"])
    result = manager.apply_missing_markers(
        SourceType.INDIVIDUAL, {"Company": "INFY", "Quarter": "2024-Q1"}
    )
    assert result == {"Company": "INFY", "Quarter": "2024-Q1", "Holding %": None}


def test_apply_missing_markers_preserves_present_values_and_new_columns(manager):
    manager.register_columns(SourceType.INDIVIDUAL, ["Company"])
    result = manager.apply_missing_markers(
        SourceType.INDIVIDUAL, {"Company": "INFY", "Brand New": "x"}
    )
    # nothing discarded; no markers needed since the only seen column is present
    assert result == {"Company": "INFY", "Brand New": "x"}


def test_apply_missing_markers_does_not_mutate_input(manager):
    manager.register_columns(SourceType.INDIVIDUAL, ["Company", "Quarter"])
    original = {"Company": "INFY"}
    manager.apply_missing_markers(SourceType.INDIVIDUAL, original)
    assert original == {"Company": "INFY"}


def test_apply_missing_markers_matches_seen_column_by_canonical_name(manager):
    manager.register_columns(SourceType.INDIVIDUAL, ["Stock Name"])
    # present under a differently-cased spelling -> no duplicate marker added
    result = manager.apply_missing_markers(
        SourceType.INDIVIDUAL, {"stock_name": "WIPRO"}
    )
    assert result == {"stock_name": "WIPRO"}


def test_apply_missing_markers_no_registry_returns_copy(manager):
    columns = {"A": "1"}
    result = manager.apply_missing_markers(SourceType.FII, columns)
    assert result == {"A": "1"}
    assert result is not columns


def test_normalize_inserts_missing_marker_for_previously_seen_column(manager):
    first = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="A",
        columns=OrderedDict([("Company", "INFY"), ("Quarter", "2024-Q1"),
                             ("Holding %", "5.1")]),
    )
    manager.normalize(first)
    # second record drops the "Holding %" column
    second = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="A",
        columns=OrderedDict([("Company", "TCS"), ("Quarter", "2024-Q2")]),
    )
    rec = manager.normalize(second)
    assert rec.extra_columns["Company"] == "TCS"
    assert rec.extra_columns["Quarter"] == "2024-Q2"
    # previously-seen-but-now-absent column gets an explicit None marker
    assert "Holding %" in rec.extra_columns
    assert rec.extra_columns["Holding %"] is None


def test_normalize_new_column_grows_registry_without_markers(manager):
    first = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="A",
        columns=OrderedDict([("Company", "INFY"), ("Quarter", "2024-Q1")]),
    )
    rec1 = manager.normalize(first)
    assert rec1.extra_columns == {"Company": "INFY", "Quarter": "2024-Q1"}
    # second record introduces a brand-new column; all columns present, no markers
    second = RawRecord(
        source=SourceType.INDIVIDUAL,
        entity="A",
        columns=OrderedDict([("Company", "TCS"), ("Quarter", "2024-Q2"),
                             ("New Col", "z")]),
    )
    rec2 = manager.normalize(second)
    assert rec2.extra_columns == {"Company": "TCS", "Quarter": "2024-Q2", "New Col": "z"}


def test_normalize_marker_insertion_is_per_source(manager):
    manager.normalize(
        RawRecord(
            source=SourceType.INDIVIDUAL,
            entity="A",
            columns=OrderedDict([("Company", "INFY"), ("Holding %", "5.1")]),
        )
    )
    # a different source is unaffected by INDIVIDUAL's registry
    rec = manager.normalize(
        RawRecord(
            source=SourceType.MUTUAL_FUND,
            entity="F",
            columns=OrderedDict([("Fund Name", "SBI"), ("Company", "TCS"),
                                 ("Change", "0.5"), ("Period", "2024-02")]),
        )
    )
    assert "Holding %" not in rec.extra_columns


def test_normalize_column_rename_marks_old_name_and_keeps_new(manager):
    # run 1 uses "Company"; run 2 renames it to "Company Name"
    manager.normalize(
        RawRecord(
            source=SourceType.INDIVIDUAL,
            entity="A",
            columns=OrderedDict([("Company", "INFY"), ("Quarter", "2024-Q1")]),
        )
    )
    rec = manager.normalize(
        RawRecord(
            source=SourceType.INDIVIDUAL,
            entity="A",
            columns=OrderedDict([("Company Name", "TCS"), ("Quarter", "2024-Q2")]),
        )
    )
    assert rec.extra_columns["Company Name"] == "TCS"
    # the old column name is preserved with a missing-value marker
    assert rec.extra_columns["Company"] is None
