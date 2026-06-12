"""Unit tests for AnalysisEngine.industry_focus (task 10.1).

Covers aggregation by industry, the optional reporting-period filter, grouping
of missing/blank industries under "Unknown", deterministic ordering, and the
empty-result-with-message behavior (Requirements 9.1, 9.2, 9.3).

The property test for industry focus lives in task 10.2 and is intentionally
not included here.
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from tracker.analysis import UNKNOWN_INDUSTRY, AnalysisEngine
from tracker.models import ReportingPeriod
from tracker.store import Holding, Stock, init_db


@pytest.fixture
def engine(tmp_path):
    return init_db(tmp_path / "tracker.db")


def _seed(session: Session, stocks, holdings) -> None:
    """Insert ``stocks`` as (stock_id, industry) and ``holdings`` rows.

    ``holdings`` is a list of (entity, stock_id, reporting_period) tuples with
    source INDIVIDUAL.
    """
    for stock_id, industry in stocks:
        session.add(Stock(stock_id=stock_id, industry=industry))
    session.flush()
    for entity, stock_id, period in holdings:
        session.add(
            Holding(
                source="INDIVIDUAL",
                entity=entity,
                stock_id=stock_id,
                reporting_period=period,
            )
        )
    session.commit()


def test_aggregates_counts_by_industry(engine):
    with Session(engine) as session:
        _seed(
            session,
            stocks=[("INFY", "IT"), ("TCS", "IT"), ("HDFC", "Banking")],
            holdings=[
                ("A", "INFY", "2024-Q1"),
                ("B", "TCS", "2024-Q1"),
                ("C", "HDFC", "2024-Q1"),
            ],
        )
    result = AnalysisEngine(engine).industry_focus()

    assert result.message is None
    assert result.total == 3
    counts = {c.industry: c.count for c in result.counts}
    assert counts == {"IT": 2, "Banking": 1}


def test_counts_holdings_not_distinct_stocks(engine):
    # Two different investors holding the same stock => two holdings.
    with Session(engine) as session:
        _seed(
            session,
            stocks=[("INFY", "IT")],
            holdings=[("A", "INFY", "2024-Q1"), ("B", "INFY", "2024-Q1")],
        )
    result = AnalysisEngine(engine).industry_focus()
    assert result.total == 2
    assert result.counts[0].industry == "IT"
    assert result.counts[0].count == 2


@pytest.mark.parametrize("industry", [None, "", "   "])
def test_missing_or_blank_industry_grouped_as_unknown(engine, industry):
    with Session(engine) as session:
        _seed(
            session,
            stocks=[("XYZ", industry)],
            holdings=[("A", "XYZ", "2024-Q1")],
        )
    result = AnalysisEngine(engine).industry_focus()
    assert [c.industry for c in result.counts] == [UNKNOWN_INDUSTRY]
    assert result.counts[0].count == 1


def test_reporting_period_filter_restricts_holdings(engine):
    with Session(engine) as session:
        _seed(
            session,
            stocks=[("INFY", "IT"), ("TCS", "IT")],
            holdings=[
                ("A", "INFY", "2024-Q1"),
                ("B", "TCS", "2024-Q2"),
            ],
        )
    engine_under_test = AnalysisEngine(engine)
    q1 = engine_under_test.industry_focus(ReportingPeriod.quarterly(2024, 1))

    assert q1.reporting_period == "2024-Q1"
    assert q1.total == 1
    assert q1.counts[0].count == 1


def test_industry_label_trimmed(engine):
    with Session(engine) as session:
        _seed(
            session,
            stocks=[("INFY", "  IT  ")],
            holdings=[("A", "INFY", "2024-Q1")],
        )
    result = AnalysisEngine(engine).industry_focus()
    assert result.counts[0].industry == "IT"


def test_ordering_is_count_desc_then_name_asc(engine):
    with Session(engine) as session:
        _seed(
            session,
            stocks=[
                ("A1", "Zeta"),
                ("A2", "Alpha"),
                ("A3", "Alpha"),
                ("A4", "Beta"),
            ],
            holdings=[
                ("i", "A1", "2024-Q1"),  # Zeta: 1
                ("i", "A2", "2024-Q1"),  # Alpha: 2
                ("j", "A3", "2024-Q1"),
                ("i", "A4", "2024-Q1"),  # Beta: 1
            ],
        )
    result = AnalysisEngine(engine).industry_focus()
    ordered = [(c.industry, c.count) for c in result.counts]
    # Alpha (2) first; then Beta and Zeta tie at 1 -> alphabetical.
    assert ordered == [("Alpha", 2), ("Beta", 1), ("Zeta", 1)]


def test_empty_result_no_holdings(engine):
    result = AnalysisEngine(engine).industry_focus()
    assert result.counts == []
    assert result.total == 0
    assert result.message is not None
    assert "No holdings" in result.message


def test_empty_result_when_period_matches_nothing(engine):
    with Session(engine) as session:
        _seed(
            session,
            stocks=[("INFY", "IT")],
            holdings=[("A", "INFY", "2024-Q1")],
        )
    result = AnalysisEngine(engine).industry_focus(ReportingPeriod.quarterly(2024, 4))
    assert result.counts == []
    assert result.reporting_period == "2024-Q4"
    assert result.message is not None
    assert "2024-Q4" in result.message


def test_accepts_session_as_well_as_engine(engine):
    with Session(engine) as session:
        _seed(
            session,
            stocks=[("INFY", "IT")],
            holdings=[("A", "INFY", "2024-Q1")],
        )
        result = AnalysisEngine(session).industry_focus()
    assert result.total == 1
    assert result.counts[0].industry == "IT"
