"""Unit tests for the core domain models (enums, value objects, result types).

These cover construction, the canonical reporting-period key/parse round-trip,
the decision and retry-result constructors, and the analysis result helpers.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime

import pytest

from tracker.models import (
    CollectionAction,
    CollectionDecision,
    CombinationEntry,
    CombinationResult,
    IndustryCount,
    IndustryFocusResult,
    NormalizedRecord,
    RawRecord,
    ReportingPeriod,
    RetryResult,
    SourceType,
    SuccessRateResult,
    SuperstarCategory,
    UpsertOutcome,
)


def test_source_type_values():
    assert {s.value for s in SourceType} == {
        "INDIVIDUAL",
        "INSTITUTIONAL",
        "FII",
        "BULK_BLOCK",
        "MUTUAL_FUND",
    }
    # str-backed enum compares equal to its raw value
    assert SourceType.FII == "FII"


def test_superstar_category_maps_to_source_type():
    assert SuperstarCategory.INDIVIDUAL.source_type is SourceType.INDIVIDUAL
    assert SuperstarCategory.INSTITUTIONAL.source_type is SourceType.INSTITUTIONAL
    assert SuperstarCategory.FII.source_type is SourceType.FII


def test_upsert_outcome_values():
    assert {o.value for o in UpsertOutcome} == {"INSERTED", "UPDATED"}


def test_reporting_period_quarterly_key_and_parse():
    period = ReportingPeriod.quarterly(2024, 1)
    assert period.key == "2024-Q1"
    assert period.is_quarterly
    assert ReportingPeriod.parse("2024-Q1") == period
    assert str(period) == "2024-Q1"


def test_reporting_period_monthly_key_and_parse():
    period = ReportingPeriod.monthly(2024, 3)
    assert period.key == "2024-03"
    assert not period.is_quarterly
    assert ReportingPeriod.parse("2024-03") == period


@pytest.mark.parametrize("bad", ["2024", "2024-Q5", "2024-13", "2024-00", "garbage"])
def test_reporting_period_parse_rejects_invalid(bad):
    with pytest.raises(ValueError):
        ReportingPeriod.parse(bad)


def test_reporting_period_requires_exactly_one_of_quarter_or_month():
    with pytest.raises(ValueError):
        ReportingPeriod(year=2024)
    with pytest.raises(ValueError):
        ReportingPeriod(year=2024, quarter=1, month=3)


def test_raw_record_preserves_column_order():
    columns = OrderedDict([("Stock", "INFY"), ("Qty", "100"), ("New Col", None)])
    rec = RawRecord(
        source=SourceType.BULK_BLOCK,
        entity="Some Fund",
        columns=columns,
        scraped_at=datetime(2024, 1, 1, 12, 0, 0),
    )
    assert list(rec.columns.keys()) == ["Stock", "Qty", "New Col"]
    assert rec.columns["New Col"] is None


def test_normalized_record_defaults():
    rec = NormalizedRecord(
        source=SourceType.INDIVIDUAL,
        entity="Investor A",
        stock_id="INFY",
        reporting_period="2024-Q1",
    )
    assert rec.deal_type is None
    assert rec.quantity is None
    assert rec.extra_columns == {}


def test_normalized_record_deal_fields():
    rec = NormalizedRecord(
        source=SourceType.BULK_BLOCK,
        entity="Trader X",
        stock_id="TCS",
        reporting_period=None,
        deal_type="BUY",
        quantity=1000.0,
        price=3500.5,
        deal_date=date(2024, 5, 1),
        extra_columns={"Exchange": "NSE"},
    )
    assert rec.deal_date == date(2024, 5, 1)
    assert rec.extra_columns["Exchange"] == "NSE"


def test_collection_decision_collect():
    decision = CollectionDecision.collect("data is stale")
    assert decision.action is CollectionAction.COLLECT
    assert decision.should_collect is True
    assert decision.reason == "data is stale"


def test_collection_decision_skip():
    decision = CollectionDecision.skip_up_to_date("already current")
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE
    assert decision.should_collect is False


def test_retry_result_success():
    result: RetryResult[int] = RetryResult.success(42, attempts=2)
    assert result.is_success
    assert result.value == 42
    assert result.attempts == 2
    assert result.unwrap() == 42


def test_retry_result_terminal_failure_unwrap_raises():
    err = ValueError("boom")
    result: RetryResult[int] = RetryResult.terminal_failure(err, attempts=3)
    assert not result.is_success
    assert result.error is err
    assert result.attempts == 3
    with pytest.raises(ValueError, match="boom"):
        result.unwrap()


def test_industry_focus_result_total():
    result = IndustryFocusResult(
        counts=[IndustryCount("IT", 3), IndustryCount("Banking", 2)],
        reporting_period="2024-Q1",
    )
    assert result.total == 5


def test_industry_focus_empty_result_carries_message():
    result = IndustryFocusResult(message="No holdings match the filter.")
    assert result.counts == []
    assert result.total == 0
    assert result.message


def test_success_rate_result_fields():
    result = SuccessRateResult(
        superstar="Investor A",
        success_rate=66.6667,
        evaluable_count=3,
        excluded_count=1,
        success_count=2,
        positive_return_threshold=0.1,
        holding_window_days=365,
    )
    assert result.evaluable_count == 3
    assert result.excluded_count == 1
    assert result.positive_return_threshold == 0.1


def test_combination_result_holds_entries():
    result = CombinationResult(
        combinations=[
            CombinationEntry(["A", "B"], common_pick_count=4, evaluable_count=4,
                             success_count=3, success_rate=75.0),
        ],
        min_common_picks=2,
        positive_return_threshold=0.0,
        holding_window_days=365,
    )
    assert result.combinations[0].success_rate == 75.0
    assert result.min_common_picks == 2
