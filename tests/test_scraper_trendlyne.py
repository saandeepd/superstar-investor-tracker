"""Unit tests for the Trendlyne superstar-holdings scraper (task 8.1).

These cover the pure, browser-free pieces: JSON/DOM parsing into RawRecords and
the hybrid (JSON-preferred, DOM-fallback) selection plus per-target retry
isolation, using an injected fetcher so no live browser/network is needed. The
broader offline fixture suite lives in task 8.4.
"""

from __future__ import annotations

from collections import OrderedDict

from tracker.config import RetryPolicy
from tracker.models import SourceType, SuperstarCategory
from tracker.retry import RetryHandler
from tracker.scraper import (
    DealsScrapeResult,
    ScrapeResult,
    TrendlyneScraper,
    records_from_html,
    records_from_json,
)


def _scraper(fetcher) -> TrendlyneScraper:
    handler = RetryHandler(RetryPolicy(max_attempts=2, wait_seconds=0), sleep=lambda _s: None)
    return TrendlyneScraper(handler, fetcher=fetcher)


# -- JSON parsing ------------------------------------------------------------

def test_records_from_json_list_of_objects_preserves_column_names():
    payload = [
        {"Stock": "TCS", "Holding %": "5.1"},
        {"Stock": "INFY", "Holding %": "3.2"},
    ]
    records = records_from_json(payload, source=SourceType.INDIVIDUAL, entity="R. Damani")

    assert [r.columns["Stock"] for r in records] == ["TCS", "INFY"]
    assert records[0].entity == "R. Damani"
    assert records[0].source is SourceType.INDIVIDUAL
    assert list(records[0].columns.keys()) == ["Stock", "Holding %"]


def test_records_from_json_columns_plus_positional_rows():
    payload = {
        "columns": ["Stock", "Quarter"],
        "data": [["TCS", "2024-Q1"], ["INFY", "2024-Q1"]],
    }
    records = records_from_json(payload, source=SourceType.FII, entity="Fund X")

    assert len(records) == 2
    assert records[0].columns == OrderedDict([("Stock", "TCS"), ("Quarter", "2024-Q1")])


def test_records_from_json_unrecognized_shape_yields_nothing():
    assert records_from_json({"unrelated": 1}, source=SourceType.INDIVIDUAL, entity="x") == []


# -- DOM parsing -------------------------------------------------------------

def test_records_from_html_extracts_table_rows_with_headers():
    html = """
    <table>
      <thead><tr><th>Stock</th><th>Quarter</th></tr></thead>
      <tbody>
        <tr><td><a href="/x">TCS</a></td><td>2024-Q1</td></tr>
        <tr><td>INFY</td><td>2024-Q1</td></tr>
      </tbody>
    </table>
    """
    records = records_from_html(html, source=SourceType.INSTITUTIONAL, entity="LIC")

    assert len(records) == 2
    assert records[0].columns["Stock"] == "TCS"  # nested anchor text extracted
    assert records[1].columns["Quarter"] == "2024-Q1"


def test_records_from_html_picks_table_with_most_rows():
    html = """
    <table><tr><th>Nav</th></tr><tr><td>menu</td></tr></table>
    <table>
      <tr><th>Stock</th></tr>
      <tr><td>TCS</td></tr><tr><td>INFY</td></tr><tr><td>WIPRO</td></tr>
    </table>
    """
    records = records_from_html(html, source=SourceType.INDIVIDUAL, entity="x")
    assert [r.columns["Stock"] for r in records] == ["TCS", "INFY", "WIPRO"]


# -- Hybrid strategy + retry -------------------------------------------------

def test_hybrid_prefers_json_over_dom():
    scrape = ScrapeResult(
        json_payloads=[[{"Stock": "TCS"}]],
        html="<table><tr><th>Stock</th></tr><tr><td>DOM_ONLY</td></tr></table>",
    )
    scraper = _scraper(lambda category, target: scrape)
    records = list(
        scraper.collect_superstar_holdings(SuperstarCategory.INDIVIDUAL, ["damani"])
    )
    assert [r.columns["Stock"] for r in records] == ["TCS"]


def test_hybrid_falls_back_to_dom_when_json_empty():
    scrape = ScrapeResult(
        json_payloads=[{"unusable": True}],
        html="<table><tr><th>Stock</th></tr><tr><td>INFY</td></tr></table>",
    )
    scraper = _scraper(lambda category, target: scrape)
    records = list(
        scraper.collect_superstar_holdings(SuperstarCategory.FII, ["fund"])
    )
    assert [r.columns["Stock"] for r in records] == ["INFY"]


def test_each_target_processed_and_failures_isolated():
    calls: list[str] = []

    def fetcher(category, target):
        calls.append(target)
        if target == "bad":
            raise RuntimeError("unreachable profile")
        return ScrapeResult(json_payloads=[[{"Stock": target.upper()}]])

    scraper = _scraper(fetcher)
    records = list(
        scraper.collect_superstar_holdings(
            SuperstarCategory.INDIVIDUAL, ["a", "bad", "b"]
        )
    )

    # Every target attempted; the failing one is retried (2 attempts) then skipped.
    assert calls == ["a", "bad", "bad", "b"]
    assert [r.entity for r in records] == ["A", "B"]
    assert [r.columns["Stock"] for r in records] == ["A", "B"]


def test_source_type_matches_category():
    scrape = ScrapeResult(json_payloads=[[{"Stock": "TCS"}]])
    scraper = _scraper(lambda category, target: scrape)
    records = list(
        scraper.collect_superstar_holdings(SuperstarCategory.INSTITUTIONAL, ["lic"])
    )
    assert records[0].source is SourceType.INSTITUTIONAL


# -- Mutual fund holdings (task 8.3) -----------------------------------------

def _fund_scraper(mutual_fund_fetcher) -> TrendlyneScraper:
    handler = RetryHandler(
        RetryPolicy(max_attempts=2, wait_seconds=0), sleep=lambda _s: None
    )
    return TrendlyneScraper(handler, mutual_fund_fetcher=mutual_fund_fetcher)


def test_mutual_fund_one_record_per_holding_change_with_core_columns():
    payload = [
        {"Stock": "TCS", "Holding Change": "+1.2", "Reporting Period": "2024-03"},
        {"Stock": "INFY", "Holding Change": "-0.5", "Reporting Period": "2024-03"},
    ]
    scraper = _fund_scraper(lambda target: ScrapeResult(json_payloads=[payload]))
    records = list(scraper.collect_mutual_fund_holdings(["Axis Bluechip"]))

    assert len(records) == 2
    assert all(r.source is SourceType.MUTUAL_FUND for r in records)
    # Entity is the fund name (Requirement 3.2).
    assert all(r.entity == "Axis Bluechip" for r in records)
    # Original source-column names preserved (stock id, holding-change, period).
    assert records[0].columns["Stock"] == "TCS"
    assert records[0].columns["Holding Change"] == "+1.2"
    assert records[0].columns["Reporting Period"] == "2024-03"


def test_mutual_fund_hybrid_falls_back_to_dom():
    html = """
    <table>
      <tr><th>Stock</th><th>Holding Change</th><th>Reporting Period</th></tr>
      <tr><td>WIPRO</td><td>+0.3</td><td>2024-03</td></tr>
    </table>
    """
    scraper = _fund_scraper(
        lambda target: ScrapeResult(json_payloads=[{"unusable": True}], html=html)
    )
    records = list(scraper.collect_mutual_fund_holdings(["HDFC Top 100"]))
    assert len(records) == 1
    assert records[0].entity == "HDFC Top 100"
    assert records[0].columns["Stock"] == "WIPRO"
    assert records[0].columns["Holding Change"] == "+0.3"


def test_mutual_fund_each_target_processed_and_failures_isolated():
    calls: list[str] = []

    def fetcher(target):
        calls.append(target)
        if target == "bad":
            raise RuntimeError("fund page unreachable")
        return ScrapeResult(json_payloads=[[{"Stock": target.upper()}]])

    scraper = _fund_scraper(fetcher)
    records = list(scraper.collect_mutual_fund_holdings(["a", "bad", "b"]))

    # Every fund attempted; the failing one is retried (2 attempts) then skipped.
    assert calls == ["a", "bad", "bad", "b"]
    assert [r.entity for r in records] == ["a", "b"]
    assert [r.columns["Stock"] for r in records] == ["A", "B"]


def test_mutual_fund_record_normalizes_into_fund_fields():
    """The yielded fund records normalize to the MutualFund core fields end-to-end."""
    from tracker.schema import SchemaManager

    payload = [
        {"Stock": "TCS", "Holding Change": "+1.2", "Reporting Period": "2024-03"}
    ]
    scraper = _fund_scraper(lambda target: ScrapeResult(json_payloads=[payload]))
    record = next(iter(scraper.collect_mutual_fund_holdings(["Axis Bluechip"])))
    normalized = SchemaManager().normalize(record)

    assert normalized.source is SourceType.MUTUAL_FUND
    assert normalized.entity == "Axis Bluechip"
    assert normalized.stock_id == "TCS"
    assert normalized.reporting_period == "2024-03"
    # Holding-change preserved by name in extra_columns.
    assert normalized.extra_columns["Holding Change"] == "+1.2"


# -- Bulk/block deals (task 8.2) ---------------------------------------------

def _deals_scraper(deals_fetcher) -> TrendlyneScraper:
    handler = RetryHandler(
        RetryPolicy(max_attempts=2, wait_seconds=0), sleep=lambda _s: None
    )
    return TrendlyneScraper(handler, deals_fetcher=deals_fetcher)


def test_deals_one_record_per_deal_with_core_columns():
    payload = [
        {
            "Stock": "TCS",
            "Client Name": "Foo Capital",
            "Deal Type": "BUY",
            "Quantity": "1,000",
            "Price": "3500.5",
            "Deal Date": "2024-03-01",
        },
        {
            "Stock": "INFY",
            "Client Name": "Bar Fund",
            "Deal Type": "SELL",
            "Quantity": "500",
            "Price": "1500",
            "Deal Date": "2024-03-01",
        },
    ]
    scraper = _deals_scraper(lambda: DealsScrapeResult(json_payloads=[payload]))
    records = list(scraper.collect_bulk_block_deals())

    assert len(records) == 2
    assert all(r.source is SourceType.BULK_BLOCK for r in records)
    # The transacting entity is resolved from the row (Requirement 2.2).
    assert [r.entity for r in records] == ["Foo Capital", "Bar Fund"]
    # Original source-column names preserved.
    assert records[0].columns["Stock"] == "TCS"
    assert records[0].columns["Deal Type"] == "BUY"
    assert records[0].columns["Quantity"] == "1,000"


def test_deals_associate_shareholding_overview_by_stock():
    payload = [
        {"Stock": "TCS", "Client Name": "Foo Capital", "Deal Type": "BUY"},
        {"Stock": "INFY", "Client Name": "Bar Fund", "Deal Type": "SELL"},
    ]
    overview = {"TCS": {"promoter": 72.0, "fii": 14.5}}
    scraper = _deals_scraper(
        lambda: DealsScrapeResult(json_payloads=[payload], shareholding_overview=overview)
    )
    records = list(scraper.collect_bulk_block_deals())

    # The matching deal carries the overview under the conventional key so the
    # Data_Store persists it (Requirement 2.3); the non-matching one does not.
    assert records[0].columns["shareholding_overview"] == {"promoter": 72.0, "fii": 14.5}
    assert "shareholding_overview" not in records[1].columns


def test_deals_overview_match_is_case_and_punctuation_tolerant():
    payload = [{"Company Name": "TCS Ltd.", "Client": "Foo"}]
    overview = {"tcs ltd": {"promoter": 50.0}}
    scraper = _deals_scraper(
        lambda: DealsScrapeResult(json_payloads=[payload], shareholding_overview=overview)
    )
    records = list(scraper.collect_bulk_block_deals())
    assert records[0].columns["shareholding_overview"] == {"promoter": 50.0}


def test_deals_hybrid_falls_back_to_dom():
    html = """
    <table>
      <tr><th>Stock</th><th>Client Name</th><th>Deal Type</th></tr>
      <tr><td>WIPRO</td><td>Baz LLP</td><td>BUY</td></tr>
    </table>
    """
    scraper = _deals_scraper(
        lambda: DealsScrapeResult(json_payloads=[{"unusable": True}], html=html)
    )
    records = list(scraper.collect_bulk_block_deals())
    assert len(records) == 1
    assert records[0].entity == "Baz LLP"
    assert records[0].columns["Stock"] == "WIPRO"


def test_deals_terminal_failure_yields_nothing():
    def failing() -> DealsScrapeResult:
        raise RuntimeError("deals page unreachable")

    scraper = _deals_scraper(failing)
    assert list(scraper.collect_bulk_block_deals()) == []


def test_deals_record_normalizes_into_bulk_deal_fields():
    """The yielded deal records normalize to the BulkDeal core fields end-to-end."""
    from tracker.schema import SchemaManager

    payload = [
        {
            "Stock": "TCS",
            "Client Name": "Foo Capital",
            "Deal Type": "BUY",
            "Quantity": "1,000",
            "Price": "3500.5",
            "Deal Date": "2024-03-01",
        }
    ]
    overview = {"TCS": {"promoter": 72.0}}
    scraper = _deals_scraper(
        lambda: DealsScrapeResult(json_payloads=[payload], shareholding_overview=overview)
    )
    record = next(iter(scraper.collect_bulk_block_deals()))
    normalized = SchemaManager().normalize(record)

    assert normalized.source is SourceType.BULK_BLOCK
    assert normalized.entity == "Foo Capital"
    assert normalized.stock_id == "TCS"
    assert normalized.deal_type == "BUY"
    assert normalized.quantity == 1000.0
    assert normalized.price == 3500.5
    assert normalized.extra_columns["shareholding_overview"] == {"promoter": 72.0}
