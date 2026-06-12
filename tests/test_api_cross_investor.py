"""Tests for cross-investor analytics API endpoints.

Exercises the scorecard, consensus, overlap, consensus-backtest, and
quarterly-changes endpoints through the FastAPI TestClient with an
:class:`AppDependencies` bundle wired to a temp DB seeded with Position
and HoldingsTimeseries rows (same pattern as test_cross_investor.py).
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tracker.api import create_app
from tracker.api.dependencies import AppDependencies
from tracker.config import AppConfig, ConfigManager
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore
from tracker.store.tables import HoldingsTimeseries, Position, Stock


class FakeScraper:
    """Minimal Scraper stub; these endpoints never invoke it."""

    def collect_superstar_holdings(self, category, targets):
        return iter(())

    def collect_bulk_block_deals(self):
        return iter(())

    def collect_mutual_fund_holdings(self, targets):
        return iter(())


class _StubOrchestrator:
    pass


def _build_app(tmp_path):
    """Wire an AppDependencies bundle over a temp DB; return (client, store)."""
    config_manager = ConfigManager(tmp_path / "config.yaml")
    config_manager.update(AppConfig())
    store = DataStore(str(tmp_path / "tracker.db"))

    deps = AppDependencies(
        config_manager=config_manager,
        store=store,
        schema_manager=SchemaManager(),
        scheduler=CollectionScheduler(),
        scraper=FakeScraper(),
        orchestrator=_StubOrchestrator(),
    )
    app = create_app(dependencies=deps)
    return TestClient(app), store


def _seed_db(store: DataStore):
    """Seed the DB with Position and HoldingsTimeseries rows for testing."""
    with Session(store.engine) as session:
        # Stocks
        stocks = [
            Stock(stock_id="RELIANCE", ticker="RELIANCE", yahoo_symbol="RELIANCE.NS"),
            Stock(stock_id="TCS", ticker="TCS", yahoo_symbol="TCS.NS"),
            Stock(stock_id="INFY", ticker="INFY", yahoo_symbol="INFY.NS"),
            Stock(stock_id="HDFC", ticker="HDFC", yahoo_symbol="HDFC.NS"),
        ]
        session.add_all(stocks)
        session.flush()

        # Positions: Alice and Bob share RELIANCE and TCS; INFY only Alice; HDFC only Bob
        positions = [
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

        # HoldingsTimeseries for Alice across 3 quarters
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


# ---------------------------------------------------------------------------
# Scorecard endpoint tests
# ---------------------------------------------------------------------------


def test_scorecard_returns_win_rate_and_caveat(tmp_path):
    """GET /api/analysis/scorecard returns scorecard data + survivorship caveat."""
    client, store = _build_app(tmp_path)
    _seed_db(store)

    response = client.get("/api/analysis/scorecard", params={"investor": "Alice"})
    assert response.status_code == 200
    body = response.json()

    # Alice: 3 evaluable positions, all with positive returns → 100% win rate
    assert body["investor"] == "Alice"
    assert body["win_rate_pct"] == 100.0
    assert body["evaluable_positions"] == 3
    assert body["win_count"] == 3
    assert "survivorship_bias_caveat" in body
    assert len(body["survivorship_bias_caveat"]) > 0


def test_scorecard_404_for_unknown_investor(tmp_path):
    """GET /api/analysis/scorecard returns 404 for non-existent investor."""
    client, store = _build_app(tmp_path)
    _seed_db(store)

    response = client.get("/api/analysis/scorecard", params={"investor": "Nobody"})
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Consensus endpoint tests
# ---------------------------------------------------------------------------


def test_consensus_returns_picks_sorted_by_conviction(tmp_path):
    """GET /api/analysis/consensus returns picks sorted by conviction count."""
    client, store = _build_app(tmp_path)
    _seed_db(store)

    response = client.get("/api/analysis/consensus")
    assert response.status_code == 200
    body = response.json()

    picks = body["picks"]
    assert len(picks) > 0
    assert body["total"] == len(picks)

    # Conviction counts should be descending
    convictions = [p["conviction_count"] for p in picks]
    assert convictions == sorted(convictions, reverse=True)

    # RELIANCE and TCS have conviction_count=2 (held by both Alice and Bob)
    pick_map = {p["stock_id"]: p for p in picks}
    assert pick_map["RELIANCE"]["conviction_count"] == 2
    assert pick_map["TCS"]["conviction_count"] == 2
    assert pick_map["INFY"]["conviction_count"] == 1
    assert pick_map["HDFC"]["conviction_count"] == 1


# ---------------------------------------------------------------------------
# Overlap endpoint tests
# ---------------------------------------------------------------------------


def test_overlap_returns_jaccard(tmp_path):
    """GET /api/analysis/overlap returns intersection and Jaccard index."""
    client, store = _build_app(tmp_path)
    _seed_db(store)

    response = client.get(
        "/api/analysis/overlap",
        params={"investor_a": "Alice", "investor_b": "Bob"},
    )
    assert response.status_code == 200
    body = response.json()

    # Alice: {RELIANCE, TCS, INFY}, Bob: {RELIANCE, TCS, HDFC}
    # Intersection: {RELIANCE, TCS} (2), Union: 4, Jaccard: 0.5
    assert body["investor_a"] == "Alice"
    assert body["investor_b"] == "Bob"
    assert set(body["intersection"]) == {"RELIANCE", "TCS"}
    assert body["intersection_count"] == 2
    assert body["union_count"] == 4
    assert body["jaccard"] == 0.5


# ---------------------------------------------------------------------------
# Consensus-backtest endpoint tests
# ---------------------------------------------------------------------------


def test_consensus_backtest_returns_comparison(tmp_path):
    """GET /api/analysis/consensus-backtest returns consensus vs single stats."""
    client, store = _build_app(tmp_path)
    _seed_db(store)

    response = client.get("/api/analysis/consensus-backtest")
    assert response.status_code == 200
    body = response.json()

    # Consensus (conviction_count >= 2): Alice-RELIANCE(25), Alice-TCS(15),
    # Bob-RELIANCE(20), Bob-TCS(-5) → 4 entries, avg 13.75
    assert body["consensus_count"] == 4
    assert body["consensus_avg_return_pct"] == 13.75

    # Single (conviction_count == 1): Alice-INFY(10), Bob-HDFC(30) → 2, avg 20.0
    assert body["single_count"] == 2
    assert body["single_avg_return_pct"] == 20.0

    # Single outperformed consensus
    assert body["consensus_outperformed"] is False
    assert body["difference_pct"] == 13.75 - 20.0


# ---------------------------------------------------------------------------
# Quarterly-changes endpoint tests
# ---------------------------------------------------------------------------


def test_quarterly_changes_returns_change_types(tmp_path):
    """GET /api/analysis/quarterly-changes returns NEW/ADD/TRIM/EXIT changes."""
    client, store = _build_app(tmp_path)
    _seed_db(store)

    response = client.get(
        "/api/analysis/quarterly-changes", params={"investor": "Alice"}
    )
    assert response.status_code == 200
    body = response.json()

    assert body["investor"] == "Alice"
    changes = body["changes"]
    assert body["total"] == len(changes)
    assert len(changes) > 0

    # Build lookup by (stock_id, to_quarter)
    change_map = {(c["stock_id"], c["to_quarter"]): c for c in changes}

    # RELIANCE Q1→Q2: 3%→5% = ADD
    rel_q2 = change_map[("RELIANCE", "2023-Q2")]
    assert rel_q2["change_type"] == "ADD"
    assert rel_q2["from_pct"] == 3.0
    assert rel_q2["to_pct"] == 5.0

    # RELIANCE Q2→Q3: 5%→4% = TRIM
    rel_q3 = change_map[("RELIANCE", "2023-Q3")]
    assert rel_q3["change_type"] == "TRIM"

    # TCS Q1→Q2: 0%→2% = NEW
    tcs_q2 = change_map[("TCS", "2023-Q2")]
    assert tcs_q2["change_type"] == "NEW"

    # TCS Q2→Q3: 2%→0% = EXIT
    tcs_q3 = change_map[("TCS", "2023-Q3")]
    assert tcs_q3["change_type"] == "EXIT"
