"""Unit tests for AnalysisEngine success-rate analytics (task 10.3).

Covers the pick-return formula, the success criterion, exclusion and counting
of picks lacking price data, the no-evaluable-picks case, and the reported
threshold / holding window (Requirements 10.1, 10.2, 10.3, 10.4).

The property test for success rate lives in task 10.4 and is intentionally not
included here.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy.orm import Session

from tracker.analysis import PUBLICATION_LAG_DAYS, AnalysisEngine
from tracker.config import AnalysisConfig
from tracker.store import Holding, PriceHistory, Stock, init_db


@pytest.fixture
def engine(tmp_path):
    return init_db(tmp_path / "tracker.db")


def _publication_date(period_key: str) -> date:
    """The derived P_start search date used by the engine for ``period_key``."""
    # 2024-Q1 ends 2024-03-31; +11 days publication lag => 2024-04-11.
    quarter_end = {"Q1": (3, 31), "Q2": (6, 30), "Q3": (9, 30), "Q4": (12, 31)}
    year, q = period_key.split("-")
    month, day = quarter_end[q]
    return date(int(year), month, day) + timedelta(days=PUBLICATION_LAG_DAYS)


def _seed_holding(session: Session, entity, stock_id, period, prices) -> None:
    """Seed one stock, one holding for ``entity``, and ``prices`` history.

    ``prices`` is a list of ``(date, close_price)`` tuples.
    """
    if session.get(Stock, stock_id) is None:
        session.add(Stock(stock_id=stock_id, industry="IT"))
        session.flush()
    session.add(
        Holding(
            source="INDIVIDUAL",
            entity=entity,
            stock_id=stock_id,
            reporting_period=period,
        )
    )
    for price_date, close in prices:
        session.add(
            PriceHistory(stock_id=stock_id, price_date=price_date, close_price=close)
        )
    session.commit()


def test_pick_return_formula():
    assert AnalysisEngine.pick_return(100.0, 110.0) == pytest.approx(0.10)
    assert AnalysisEngine.pick_return(100.0, 90.0) == pytest.approx(-0.10)
    assert AnalysisEngine.pick_return(50.0, 50.0) == 0.0


def test_single_successful_pick(engine):
    start = _publication_date("2024-Q1")
    end = start + timedelta(days=365)
    with Session(engine) as session:
        _seed_holding(
            session,
            "Investor A",
            "INFY",
            "2024-Q1",
            prices=[(start, 100.0), (end, 120.0)],
        )
    result = AnalysisEngine(engine).investor_success_rate("Investor A", AnalysisConfig())

    assert result.evaluable_count == 1
    assert result.excluded_count == 0
    assert result.success_count == 1
    assert result.success_rate == pytest.approx(100.0)
    assert result.message is None


def test_pick_below_threshold_is_not_a_success(engine):
    start = _publication_date("2024-Q1")
    end = start + timedelta(days=365)
    with Session(engine) as session:
        # +5% return, threshold +10% => not a success.
        _seed_holding(
            session,
            "Investor A",
            "INFY",
            "2024-Q1",
            prices=[(start, 100.0), (end, 105.0)],
        )
    cfg = AnalysisConfig(positive_return_threshold=0.10)
    result = AnalysisEngine(engine).investor_success_rate("Investor A", cfg)

    assert result.evaluable_count == 1
    assert result.success_count == 0
    assert result.success_rate == pytest.approx(0.0)


def test_picks_missing_price_data_are_excluded_and_counted(engine):
    start = _publication_date("2024-Q1")
    end = start + timedelta(days=365)
    with Session(engine) as session:
        # Evaluable pick.
        _seed_holding(
            session,
            "Investor A",
            "INFY",
            "2024-Q1",
            prices=[(start, 100.0), (end, 150.0)],
        )
        # No price data at all -> excluded.
        _seed_holding(session, "Investor A", "TCS", "2024-Q1", prices=[])
        # Only a start price, no end price -> excluded.
        _seed_holding(
            session, "Investor A", "WIPRO", "2024-Q1", prices=[(start, 100.0)]
        )
    result = AnalysisEngine(engine).investor_success_rate("Investor A", AnalysisConfig())

    assert result.evaluable_count == 1
    assert result.excluded_count == 2
    assert result.success_count == 1
    assert result.success_rate == pytest.approx(100.0)


def test_no_evaluable_picks_reports_none(engine):
    with Session(engine) as session:
        _seed_holding(session, "Investor A", "TCS", "2024-Q1", prices=[])
    result = AnalysisEngine(engine).investor_success_rate("Investor A", AnalysisConfig())

    assert result.evaluable_count == 0
    assert result.excluded_count == 1
    assert result.success_rate is None
    assert result.message is not None
    assert "No evaluable picks" in result.message


def test_success_rate_is_percentage_over_evaluable(engine):
    start = _publication_date("2024-Q1")
    end = start + timedelta(days=365)
    with Session(engine) as session:
        # Two successes, two failures => 50%.
        _seed_holding(
            session, "Investor A", "S1", "2024-Q1", prices=[(start, 100.0), (end, 120.0)]
        )
        _seed_holding(
            session, "Investor A", "S2", "2024-Q1", prices=[(start, 100.0), (end, 130.0)]
        )
        _seed_holding(
            session, "Investor A", "F1", "2024-Q1", prices=[(start, 100.0), (end, 90.0)]
        )
        _seed_holding(
            session, "Investor A", "F2", "2024-Q1", prices=[(start, 100.0), (end, 80.0)]
        )
    result = AnalysisEngine(engine).investor_success_rate("Investor A", AnalysisConfig())

    assert result.evaluable_count == 4
    assert result.success_count == 2
    assert result.success_rate == pytest.approx(50.0)


def test_reports_threshold_and_holding_window(engine):
    cfg = AnalysisConfig(holding_window_days=180, positive_return_threshold=0.25)
    result = AnalysisEngine(engine).investor_success_rate("Nobody", cfg)

    assert result.positive_return_threshold == 0.25
    assert result.holding_window_days == 180


def test_prices_roll_forward_to_next_available_quote(engine):
    # No quote exactly on the publication date / window end; the engine should
    # roll forward to the earliest available quote on/after each target. Note
    # the window end is measured from P_start_date (the rolled-forward start
    # quote), per the documented convention.
    pub_date = _publication_date("2024-Q1")
    start_quote_date = pub_date + timedelta(days=3)  # first quote after pub date
    end_target = start_quote_date + timedelta(days=365)
    with Session(engine) as session:
        _seed_holding(
            session,
            "Investor A",
            "INFY",
            "2024-Q1",
            prices=[
                (start_quote_date, 100.0),
                (end_target + timedelta(days=2), 200.0),  # first quote after end
            ],
        )
    result = AnalysisEngine(engine).investor_success_rate("Investor A", AnalysisConfig())

    assert result.evaluable_count == 1
    assert result.success_count == 1


def test_picks_only_count_for_requested_superstar(engine):
    start = _publication_date("2024-Q1")
    end = start + timedelta(days=365)
    with Session(engine) as session:
        _seed_holding(
            session, "Investor A", "S1", "2024-Q1", prices=[(start, 100.0), (end, 120.0)]
        )
        _seed_holding(
            session, "Investor B", "S2", "2024-Q1", prices=[(start, 100.0), (end, 50.0)]
        )
    result = AnalysisEngine(engine).investor_success_rate("Investor A", AnalysisConfig())

    assert result.evaluable_count == 1
    assert result.success_count == 1


def test_holding_without_reporting_period_is_excluded(engine):
    with Session(engine) as session:
        session.add(Stock(stock_id="INFY", industry="IT"))
        session.flush()
        session.add(
            Holding(
                source="INDIVIDUAL",
                entity="Investor A",
                stock_id="INFY",
                reporting_period=None,
            )
        )
        session.commit()
    result = AnalysisEngine(engine).investor_success_rate("Investor A", AnalysisConfig())

    assert result.evaluable_count == 0
    assert result.excluded_count == 1
    assert result.success_rate is None
