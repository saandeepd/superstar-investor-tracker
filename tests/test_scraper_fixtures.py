"""Offline, deterministic integration tests against saved fixtures (task 8.4).

These exercise :class:`TrendlyneScraper` end-to-end against *captured-style*
HTML/JSON fixtures for every source (superstar individual/institutional/FII
holdings, bulk/block deals, mutual fund holdings). Fixtures live under
``tests/fixtures/trendlyne/`` and ship both a JSON/XHR payload sample and a
rendered HTML table sample per source.

Everything is injected through the scraper's ``fetcher`` arguments, so no
browser or network is involved and the results are fully deterministic. For
each source we assert:

* exactly one ``RawRecord`` is produced per source row;
* the original source-column names are preserved on each record;
* the core fields normalize correctly through the Schema_Manager (stock id,
  entity, reporting period for holdings; stock/entity/deal type/qty/price/date
  for deals; fund/stock/holding-change/period for funds);
* both the JSON-payload path and the DOM/HTML fallback path yield the same rows.

Validates: Requirements 1.1, 1.2, 1.3, 2.1, 3.1
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tracker.config import RetryPolicy
from tracker.models import SourceType, SuperstarCategory
from tracker.retry import RetryHandler
from tracker.schema import SchemaManager
from tracker.scraper import (
    DealsScrapeResult,
    ScrapeResult,
    TrendlyneScraper,
)

FIXTURES = Path(__file__).parent / "fixtures" / "trendlyne"


# -- fixture loading helpers -------------------------------------------------

def _load_json(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _load_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _scraper(**fetchers) -> TrendlyneScraper:
    """Build a scraper with a deterministic, no-wait retry handler."""
    handler = RetryHandler(
        RetryPolicy(max_attempts=2, wait_seconds=0), sleep=lambda _s: None
    )
    return TrendlyneScraper(handler, **fetchers)


# Each superstar category paired with its fixture files and the live target.
_HOLDINGS_CASES = [
    pytest.param(
        SuperstarCategory.INDIVIDUAL,
        SourceType.INDIVIDUAL,
        "rakesh-jhunjhunwala",
        "individual_holdings_xhr.json",
        "individual_holdings.html",
        ["Titan Company", "Tata Motors", "Star Health Insurance"],
        "2024-Q1",
        id="individual",
    ),
    pytest.param(
        SuperstarCategory.INSTITUTIONAL,
        SourceType.INSTITUTIONAL,
        "life-insurance-corporation",
        "institutional_holdings_xhr.json",
        "institutional_holdings.html",
        ["ICICI Bank", "Larsen & Toubro"],
        "2024-Q1",
        id="institutional",
    ),
    pytest.param(
        SuperstarCategory.FII,
        SourceType.FII,
        "government-of-singapore",
        "fii_holdings_xhr.json",
        "fii_holdings.html",
        ["HDFC Bank", "Reliance Industries", "Infosys"],
        "2024-Q1",
        id="fii",
    ),
]


# -- Superstar holdings (Requirements 1.1, 1.2, 1.3) -------------------------

@pytest.mark.parametrize(
    "category, source, target, json_file, html_file, expected_stocks, period",
    _HOLDINGS_CASES,
)
def test_holdings_json_payload_one_record_per_row(
    category, source, target, json_file, html_file, expected_stocks, period
):
    payload = _load_json(json_file)
    scraper = _scraper(
        fetcher=lambda cat, tgt: ScrapeResult(json_payloads=[payload])
    )

    records = list(scraper.collect_superstar_holdings(category, [target]))

    # One RawRecord per source row.
    assert len(records) == len(expected_stocks)
    assert all(r.source is source for r in records)
    # Entity is derived from the target slug (title-cased, Requirement 1.4).
    from tracker.scraper.trendlyne import TrendlyneScraper
    expected_entity = TrendlyneScraper._entity_from_target(target)
    assert all(r.entity == expected_entity for r in records)

    # Correct field extraction normalizes to the holding core fields.
    schema = SchemaManager()
    normalized = [schema.normalize(r) for r in records]
    assert [n.stock_id for n in normalized] == expected_stocks
    assert all(n.entity == expected_entity for n in normalized)
    assert all(n.reporting_period == period for n in normalized)


@pytest.mark.parametrize(
    "category, source, target, json_file, html_file, expected_stocks, period",
    _HOLDINGS_CASES,
)
def test_holdings_dom_fallback_matches_json_rows(
    category, source, target, json_file, html_file, expected_stocks, period
):
    html = _load_text(html_file)
    # No usable JSON payload -> the scraper must fall back to DOM extraction.
    scraper = _scraper(
        fetcher=lambda cat, tgt: ScrapeResult(json_payloads=[{"noise": True}], html=html)
    )

    records = list(scraper.collect_superstar_holdings(category, [target]))

    assert len(records) == len(expected_stocks)
    schema = SchemaManager()
    normalized = [schema.normalize(r) for r in records]
    assert [n.stock_id for n in normalized] == expected_stocks
    assert all(n.reporting_period == period for n in normalized)


def test_holdings_preserve_source_column_names():
    payload = _load_json("individual_holdings_xhr.json")
    scraper = _scraper(fetcher=lambda cat, tgt: ScrapeResult(json_payloads=[payload]))

    record = next(
        iter(
            scraper.collect_superstar_holdings(
                SuperstarCategory.INDIVIDUAL, ["rakesh-jhunjhunwala"]
            )
        )
    )

    # Original source-column names preserved verbatim (Requirements 7.1, 7.3).
    assert list(record.columns.keys()) == [
        "Stock",
        "Sector",
        "Holding Value (Cr)",
        "Holding %",
        "Quarter",
    ]
    assert record.columns["Sector"] == "Consumer Durables"
    assert record.columns["Holding %"] == "5.10"


# -- Bulk/block deals (Requirement 2.1) --------------------------------------

_EXPECTED_DEALS = [
    ("Adani Ports", "Plutus Wealth Management LLP", "BUY", 1250000.0, 1345.60),
    ("Zomato", "Morgan Stanley Asia Singapore Pte", "SELL", 4500000.0, 182.35),
    ("IRCTC", "Societe Generale", "BUY", 210000.0, 945.10),
]


def _deals_overview():
    return _load_json("bulk_block_shareholding_overview.json")


def test_deals_json_payload_one_record_per_deal_with_field_extraction():
    payload = _load_json("bulk_block_deals_xhr.json")
    overview = _deals_overview()
    scraper = _scraper(
        deals_fetcher=lambda: DealsScrapeResult(
            json_payloads=[payload], shareholding_overview=overview
        )
    )

    records = list(scraper.collect_bulk_block_deals())

    # One RawRecord per reported deal (Requirement 2.1).
    assert len(records) == len(_EXPECTED_DEALS)
    assert all(r.source is SourceType.BULK_BLOCK for r in records)

    schema = SchemaManager()
    normalized = [schema.normalize(r) for r in records]
    extracted = [
        (n.stock_id, n.entity, n.deal_type, n.quantity, n.price) for n in normalized
    ]
    assert extracted == _EXPECTED_DEALS
    # Deal date is extracted for every row (Requirement 2.2).
    assert [n.deal_date.isoformat() for n in normalized] == [
        "2024-03-12",
        "2024-03-12",
        "2024-03-11",
    ]


def test_deals_dom_fallback_matches_json_rows():
    html = _load_text("bulk_block_deals.html")
    scraper = _scraper(
        deals_fetcher=lambda: DealsScrapeResult(
            json_payloads=[{"noise": True}],
            html=html,
            shareholding_overview=_deals_overview(),
        )
    )

    records = list(scraper.collect_bulk_block_deals())

    assert len(records) == len(_EXPECTED_DEALS)
    schema = SchemaManager()
    normalized = [schema.normalize(r) for r in records]
    extracted = [
        (n.stock_id, n.entity, n.deal_type, n.quantity, n.price) for n in normalized
    ]
    assert extracted == _EXPECTED_DEALS


def test_deals_associate_shareholding_overview_by_stock():
    payload = _load_json("bulk_block_deals_xhr.json")
    scraper = _scraper(
        deals_fetcher=lambda: DealsScrapeResult(
            json_payloads=[payload], shareholding_overview=_deals_overview()
        )
    )

    records = list(scraper.collect_bulk_block_deals())
    by_stock = {r.columns["Stock"]: r for r in records}

    # Stocks present in the overview carry it; the one absent does not
    # (Requirement 2.3).
    assert by_stock["Adani Ports"].columns["shareholding_overview"]["fii"] == 13.74
    assert by_stock["Zomato"].columns["shareholding_overview"]["promoter"] == 0.0
    assert "shareholding_overview" not in by_stock["IRCTC"].columns


def test_deals_preserve_source_column_names():
    payload = _load_json("bulk_block_deals_xhr.json")
    scraper = _scraper(
        deals_fetcher=lambda: DealsScrapeResult(json_payloads=[payload])
    )
    record = next(iter(scraper.collect_bulk_block_deals()))

    assert list(record.columns.keys()) == [
        "Stock",
        "Client Name",
        "Deal Type",
        "Quantity",
        "Price",
        "Deal Date",
        "Exchange",
    ]


# -- Mutual fund holdings (Requirement 3.1) ----------------------------------

_EXPECTED_FUND_ROWS = [
    ("HDFC Bank", "+0.42", "2024-03"),
    ("Bharti Airtel", "-0.15", "2024-03"),
    ("Sun Pharma", "+1.03", "2024-03"),
]
_FUND_TARGET = "axis-bluechip-fund"


def test_mutual_fund_json_payload_one_record_per_holding_change():
    payload = _load_json("mutual_fund_holdings_xhr.json")
    scraper = _scraper(
        mutual_fund_fetcher=lambda tgt: ScrapeResult(json_payloads=[payload])
    )

    records = list(scraper.collect_mutual_fund_holdings([_FUND_TARGET]))

    # One RawRecord per holding change (Requirement 3.1).
    assert len(records) == len(_EXPECTED_FUND_ROWS)
    assert all(r.source is SourceType.MUTUAL_FUND for r in records)
    assert all(r.entity == _FUND_TARGET for r in records)

    schema = SchemaManager()
    normalized = [schema.normalize(r) for r in records]
    # fund (entity), stock id, holding-change, period (Requirement 3.2).
    extracted = [
        (n.entity, n.stock_id, n.extra_columns["Holding Change"], n.reporting_period)
        for n in normalized
    ]
    assert extracted == [
        (_FUND_TARGET, stock, change, period)
        for stock, change, period in _EXPECTED_FUND_ROWS
    ]


def test_mutual_fund_dom_fallback_matches_json_rows():
    html = _load_text("mutual_fund_holdings.html")
    scraper = _scraper(
        mutual_fund_fetcher=lambda tgt: ScrapeResult(
            json_payloads=[{"noise": True}], html=html
        )
    )

    records = list(scraper.collect_mutual_fund_holdings([_FUND_TARGET]))

    assert len(records) == len(_EXPECTED_FUND_ROWS)
    schema = SchemaManager()
    normalized = [schema.normalize(r) for r in records]
    extracted = [
        (n.stock_id, n.extra_columns["Holding Change"], n.reporting_period)
        for n in normalized
    ]
    assert extracted == _EXPECTED_FUND_ROWS


def test_mutual_fund_preserve_source_column_names():
    payload = _load_json("mutual_fund_holdings_xhr.json")
    scraper = _scraper(
        mutual_fund_fetcher=lambda tgt: ScrapeResult(json_payloads=[payload])
    )
    record = next(iter(scraper.collect_mutual_fund_holdings([_FUND_TARGET])))

    assert list(record.columns.keys()) == [
        "Stock",
        "Holding Change",
        "Reporting Period",
        "Holding %",
    ]
