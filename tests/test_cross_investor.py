"""Tests for the cross-investor analytics module.

Uses a fresh in-memory SQLite database seeded with Position and
HoldingsTimeseries rows directly (no scraping or yfinance dependency).
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tracker.analysis.cross_investor import (
    ConsensusBacktestResult,
    ConsensusPick,
    OverlapResult,
    PositionChange,
    consensus_backtest,
    consensus_picks,
    investor_scorecard_from_db,
    portfolio_overlap,
    quarterly_changes,
)
from tracker.store.tables import Base, HoldingsTimeseries, Position, Stock


@pytest.fixture
def engine():
    """Create an in-memory SQLite engine with all tables."""
    eng = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(eng)
    return eng


@pytest.fixture
def seeded_engine(engine):
    """Engine seeded with test data for cross-investor analytics."""
    with Session(engine) as session:
        # Create stocks first (for FK constraints)
        stocks = [
            Stock(stock_id="RELIANCE", ticker="RELIANCE", yahoo_symbol="RELIANCE.NS"),
            Stock(stock_id="TCS", ticker="TCS", yahoo_symbol="TCS.NS"),
            Stock(stock_id="INFY", ticker="INFY", yahoo_symbol="INFY.NS"),
            Stock(stock_id="HDFC", ticker="HDFC", yahoo_symbol="HDFC.NS"),
            Stock(stock_id="WIPRO", ticker="WIPRO", yahoo_symbol="WIPRO.NS"),
        ]
        session.add_all(stocks)
        session.flush()

        # Positions: 2 investors share RELIANCE and TCS; INFY is only held by Alice
        positions = [
            # Alice holds RELIANCE, TCS, INFY
            Position(
                investor="Alice", category="superstar", stock_id="RELIANCE",
                ticker="RELIANCE", yahoo_symbol="RELIANCE.NS", status="ACTIVE",
                entry_quarter="2023-Q1", entry_price=2400.0, exit_price=None,
                total_return_pct=25.0, cagr_pct=20.0, holding_days=365,
                latest_holding_pct=5.0, holding_value_cr=100.0,
                conviction_count=2, evaluable=True,
            ),
            Position(
                investor="Alice", category="superstar", stock_id="TCS",
                ticker="TCS", yahoo_symbol="TCS.NS", status="ACTIVE",
                entry_quarter="2023-Q1", entry_price=3200.0, exit_price=None,
                total_return_pct=15.0, cagr_pct=12.0, holding_days=365,
                latest_holding_pct=3.0, holding_value_cr=80.0,
                conviction_count=2, evaluable=True,
            ),
            Position(
                investor="Alice", category="superstar", stock_id="INFY",
                ticker="INFY", yahoo_symbol="INFY.NS", status="ACTIVE",
                entry_quarter="2023-Q2", entry_price=1400.0, exit_price=None,
                total_return_pct=10.0, cagr_pct=8.0, holding_days=270,
                latest_holding_pct=2.0, holding_value_cr=50.0,
                conviction_count=1, evaluable=True,
            ),
            # Bob holds RELIANCE, TCS, HDFC
            Position(
                investor="Bob", category="superstar", stock_id="RELIANCE",
                ticker="RELIANCE", yahoo_symbol="RELIANCE.NS", status="ACTIVE",
                entry_quarter="2023-Q2", entry_price=2500.0, exit_price=None,
                total_return_pct=20.0, cagr_pct=18.0, holding_days=300,
                latest_holding_pct=4.0, holding_value_cr=90.0,
                conviction_count=2, evaluable=True,
            ),
            Position(
                investor="Bob", category="superstar", stock_id="TCS",
                ticker="TCS", yahoo_symbol="TCS.NS", status="EXITED",
                entry_quarter="2022-Q4", entry_price=3000.0, exit_price=3500.0,
                total_return_pct=-5.0, cagr_pct=-4.0, holding_days=200,
                latest_holding_pct=0.0, holding_value_cr=0.0,
                conviction_count=2, evaluable=True,
            ),
            Position(
                investor="Bob", category="superstar", stock_id="HDFC",
                ticker="HDFC", yahoo_symbol="HDFC.NS", status="ACTIVE",
                entry_quarter="2023-Q1", entry_price=2700.0, exit_price=None,
                total_return_pct=30.0, cagr_pct=25.0, holding_days=400,
                latest_holding_pct=6.0, holding_value_cr=120.0,
                conviction_count=1, evaluable=True,
            ),
        ]
        session.add_all(positions)

        # HoldingsTimeseries for Alice across 3 quarters for quarterly_changes
        timeseries = [
            # RELIANCE: present all 3 quarters, increasing then decreasing
            HoldingsTimeseries(
                investor="Alice", category="superstar", stock_id="RELIANCE",
                ticker="RELIANCE", quarter="2023-Q1", holding_pct=3.0,
                qty=1000, value_cr=50.0,
            ),
            HoldingsTimeseries(
                investor="Alice", category="superstar", stock_id="RELIANCE",
                ticker="RELIANCE", quarter="2023-Q2", holding_pct=5.0,
                qty=1500, value_cr=75.0,
            ),
            HoldingsTimeseries(
                investor="Alice", category="superstar", stock_id="RELIANCE",
                ticker="RELIANCE", quarter="2023-Q3", holding_pct=4.0,
                qty=1200, value_cr=60.0,
            ),
            # TCS: new in Q2, exits in Q3
            HoldingsTimeseries(
                investor="Alice", category="superstar", stock_id="TCS",
                ticker="TCS", quarter="2023-Q1", holding_pct=0.0,
                qty=0, value_cr=0.0,
            ),
            HoldingsTimeseries(
                investor="Alice", category="superstar", stock_id="TCS",
                ticker="TCS", quarter="2023-Q2", holding_pct=2.0,
                qty=500, value_cr=30.0,
            ),
            HoldingsTimeseries(
                investor="Alice", category="superstar", stock_id="TCS",
                ticker="TCS", quarter="2023-Q3", holding_pct=0.0,
                qty=0, value_cr=0.0,
            ),
        ]
        session.add_all(timeseries)
        session.commit()

    return engine


# ---------------------------------------------------------------------------
# consensus_picks tests
# ---------------------------------------------------------------------------


class TestConsensusPicks:
    def test_counts_investors_correctly(self, seeded_engine):
        """RELIANCE and TCS have 2 investors each; INFY and HDFC have 1."""
        picks = consensus_picks(seeded_engine)
        pick_map = {p.stock_id: p for p in picks}

        assert pick_map["RELIANCE"].conviction_count == 2
        assert pick_map["TCS"].conviction_count == 2
        assert pick_map["INFY"].conviction_count == 1
        assert pick_map["HDFC"].conviction_count == 1

    def test_sorted_by_conviction_descending(self, seeded_engine):
        picks = consensus_picks(seeded_engine)
        convictions = [p.conviction_count for p in picks]
        assert convictions == sorted(convictions, reverse=True)

    def test_investors_list_populated(self, seeded_engine):
        picks = consensus_picks(seeded_engine)
        pick_map = {p.stock_id: p for p in picks}

        assert set(pick_map["RELIANCE"].investors) == {"Alice", "Bob"}
        assert pick_map["INFY"].investors == ["Alice"]

    def test_avg_return_computed(self, seeded_engine):
        picks = consensus_picks(seeded_engine)
        pick_map = {p.stock_id: p for p in picks}

        # RELIANCE: Alice 25%, Bob 20% → avg 22.5%
        assert pick_map["RELIANCE"].avg_return_pct == pytest.approx(22.5)
        # TCS: Alice 15%, Bob -5% → avg 5.0%
        assert pick_map["TCS"].avg_return_pct == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# portfolio_overlap tests
# ---------------------------------------------------------------------------


class TestPortfolioOverlap:
    def test_overlap_computed_correctly(self, seeded_engine):
        """Alice has {RELIANCE, TCS, INFY}, Bob has {RELIANCE, TCS, HDFC}."""
        result = portfolio_overlap(seeded_engine, "Alice", "Bob")

        assert result.investor_a == "Alice"
        assert result.investor_b == "Bob"
        assert set(result.intersection) == {"RELIANCE", "TCS"}
        assert result.intersection_count == 2
        assert result.union_count == 4  # RELIANCE, TCS, INFY, HDFC
        assert result.jaccard == pytest.approx(2.0 / 4.0)

    def test_empty_portfolios_jaccard_zero(self, engine):
        """Two investors with no positions → jaccard 0.0."""
        result = portfolio_overlap(engine, "Nobody", "Ghost")

        assert result.intersection == []
        assert result.intersection_count == 0
        assert result.union_count == 0
        assert result.jaccard == 0.0

    def test_identical_portfolios_jaccard_one(self, engine):
        """Same investor vs itself → jaccard 1.0."""
        with Session(engine) as session:
            session.add(Stock(stock_id="X", ticker="X"))
            session.add(
                Position(
                    investor="Same", category="cat", stock_id="X",
                    conviction_count=1, evaluable=False,
                )
            )
            session.commit()

        result = portfolio_overlap(engine, "Same", "Same")
        assert result.jaccard == pytest.approx(1.0)
        assert result.intersection_count == 1


# ---------------------------------------------------------------------------
# consensus_backtest tests
# ---------------------------------------------------------------------------


class TestConsensusBacktest:
    def test_splits_consensus_vs_single(self, seeded_engine):
        result = consensus_backtest(seeded_engine)

        # Consensus (conviction_count >= 2): RELIANCE(Alice), TCS(Alice),
        # RELIANCE(Bob), TCS(Bob) → 4 entries
        assert result.consensus_count == 4
        # Single (conviction_count == 1): INFY(Alice), HDFC(Bob) → 2 entries
        assert result.single_count == 2

    def test_average_returns_correct(self, seeded_engine):
        result = consensus_backtest(seeded_engine)

        # Consensus returns: 25, 15, 20, -5 → avg = 13.75
        assert result.consensus_avg_return_pct == pytest.approx(13.75)
        # Single returns: 10, 30 → avg = 20.0
        assert result.single_avg_return_pct == pytest.approx(20.0)

    def test_outperformance_flag(self, seeded_engine):
        result = consensus_backtest(seeded_engine)

        # Single outperformed consensus here (20 > 13.75)
        assert result.consensus_outperformed is False
        assert result.difference_pct == pytest.approx(13.75 - 20.0)

    def test_empty_db(self, engine):
        result = consensus_backtest(engine)
        assert result.consensus_count == 0
        assert result.single_count == 0
        assert result.consensus_avg_return_pct is None
        assert result.single_avg_return_pct is None
        assert result.consensus_outperformed is False
        assert result.difference_pct == 0.0


# ---------------------------------------------------------------------------
# quarterly_changes tests
# ---------------------------------------------------------------------------


class TestQuarterlyChanges:
    def test_classifies_new_add_trim_exit(self, seeded_engine):
        """Alice's positions across 3 quarters should produce known changes."""
        changes = quarterly_changes(seeded_engine, "Alice")

        # Build a lookup by (stock_id, to_quarter) for easier assertions
        change_map = {(c.stock_id, c.to_quarter): c for c in changes}

        # RELIANCE Q1→Q2: 3%→5% = ADD
        rel_q2 = change_map[("RELIANCE", "2023-Q2")]
        assert rel_q2.change_type == "ADD"
        assert rel_q2.from_pct == 3.0
        assert rel_q2.to_pct == 5.0

        # RELIANCE Q2→Q3: 5%→4% = TRIM
        rel_q3 = change_map[("RELIANCE", "2023-Q3")]
        assert rel_q3.change_type == "TRIM"
        assert rel_q3.from_pct == 5.0
        assert rel_q3.to_pct == 4.0

        # TCS Q1→Q2: 0%→2% = NEW
        tcs_q2 = change_map[("TCS", "2023-Q2")]
        assert tcs_q2.change_type == "NEW"
        assert tcs_q2.from_pct == 0.0
        assert tcs_q2.to_pct == 2.0

        # TCS Q2→Q3: 2%→0% = EXIT
        tcs_q3 = change_map[("TCS", "2023-Q3")]
        assert tcs_q3.change_type == "EXIT"
        assert tcs_q3.from_pct == 2.0
        assert tcs_q3.to_pct == 0.0

    def test_ordered_newest_first(self, seeded_engine):
        changes = quarterly_changes(seeded_engine, "Alice")
        quarters = [c.to_quarter for c in changes]
        assert quarters == sorted(quarters, reverse=True)

    def test_unknown_investor_returns_empty(self, seeded_engine):
        changes = quarterly_changes(seeded_engine, "Unknown")
        assert changes == []


# ---------------------------------------------------------------------------
# investor_scorecard_from_db tests
# ---------------------------------------------------------------------------


class TestInvestorScorecardFromDb:
    def test_returns_none_for_unknown_investor(self, seeded_engine):
        result = investor_scorecard_from_db(seeded_engine, "Nobody")
        assert result is None

    def test_win_rate_correct(self, seeded_engine):
        """Alice has 3 evaluable positions with returns 25, 15, 10 → all wins."""
        scorecard = investor_scorecard_from_db(seeded_engine, "Alice")
        assert scorecard is not None
        assert scorecard.total_positions == 3
        assert scorecard.evaluable_positions == 3
        assert scorecard.win_count == 3
        assert scorecard.win_rate_pct == pytest.approx(100.0)

    def test_averages_computed(self, seeded_engine):
        """Bob has returns 20, -5, 30; avg = 15.0, median = 20.0."""
        scorecard = investor_scorecard_from_db(seeded_engine, "Bob")
        assert scorecard is not None
        assert scorecard.evaluable_positions == 3
        assert scorecard.avg_return_pct == pytest.approx(15.0)
        assert scorecard.median_return_pct == pytest.approx(20.0)

    def test_best_worst_positions(self, seeded_engine):
        scorecard = investor_scorecard_from_db(seeded_engine, "Bob")
        assert scorecard is not None
        assert scorecard.best_position is not None
        assert scorecard.worst_position is not None
        assert scorecard.best_position.total_return_pct == pytest.approx(30.0)
        assert scorecard.worst_position.total_return_pct == pytest.approx(-5.0)

    def test_avg_cagr(self, seeded_engine):
        """Alice CAGR values: 20, 12, 8 → avg 13.33..."""
        scorecard = investor_scorecard_from_db(seeded_engine, "Alice")
        assert scorecard is not None
        assert scorecard.avg_cagr_pct == pytest.approx(40.0 / 3.0)

    def test_excluded_positions_counted(self, engine):
        """Position with evaluable=False should be excluded."""
        with Session(engine) as session:
            session.add(Stock(stock_id="WIPRO", ticker="WIPRO"))
            session.add(
                Position(
                    investor="Charlie", category="superstar", stock_id="WIPRO",
                    ticker="WIPRO", yahoo_symbol="WIPRO.NS", status="ACTIVE",
                    entry_quarter="2023-Q1", conviction_count=1,
                    evaluable=False, total_return_pct=None,
                )
            )
            session.commit()

        scorecard = investor_scorecard_from_db(engine, "Charlie")
        assert scorecard is not None
        assert scorecard.total_positions == 1
        assert scorecard.evaluable_positions == 0
        assert scorecard.excluded_positions == 1
        assert scorecard.win_rate_pct is None
