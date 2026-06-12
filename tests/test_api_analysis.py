"""Tests for the analysis endpoints (task 14.3).

Exercises ``GET /api/analysis/industry-focus``, ``/success-rate``, and
``/combinations`` through the FastAPI TestClient with an :class:`AppDependencies`
bundle wired to a temp DB. The store is seeded directly (holdings via
:meth:`DataStore.upsert_record`; stock industry and PRICE_HISTORY via a session
on the store's engine) so the analysis runs over real stored data without any
network or scraping.

Covered behavior:
* industry-focus returns per-industry counts + total and honors the optional
  period filter, with HTTP 400 on an unparseable period (Requirements 9.1, 9.2,
  13.3),
* success-rate computes the rate over seeded price data, reports the
  excluded-pick count, and surfaces the *formula parameters used*
  (positive_return_threshold, holding_window_days) (Requirements 10.1, 10.4,
  13.3),
* combinations rank common-pick success rates, honor ``min_common_picks``, and
  surface the formula parameters used (Requirements 11.1, 11.3, 13.3).
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tracker.analysis import PUBLICATION_LAG_DAYS
from tracker.api import create_app
from tracker.api.dependencies import AppDependencies
from tracker.config import AnalysisConfig, AppConfig, ConfigManager
from tracker.models import NormalizedRecord, SourceType
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore, PriceHistory, Stock

# Reporting period "2024-Q1" ends 2024-03-31; the engine seeks P_start on/after
# end + PUBLICATION_LAG_DAYS. Seed prices at exactly that publication date and
# at +holding_window_days so picks are evaluable.
PERIOD_KEY = "2024-Q1"
PUB_DATE = date(2024, 3, 31) + timedelta(days=PUBLICATION_LAG_DAYS)
WINDOW_DAYS = 365
END_DATE = PUB_DATE + timedelta(days=WINDOW_DAYS)


class FakeScraper:
    """Minimal Scraper stub; the analysis endpoints never invoke it."""

    def collect_superstar_holdings(self, category, targets):
        return iter(())

    def collect_bulk_block_deals(self):
        return iter(())

    def collect_mutual_fund_holdings(self, targets):
        return iter(())


def _build_app(tmp_path, *, config=None):
    """Wire an AppDependencies bundle over a temp DB; return (client, deps)."""
    config_manager = ConfigManager(tmp_path / "config.yaml")
    config_manager.update(config or AppConfig())
    store = DataStore(str(tmp_path / "tracker.db"))

    class _StubOrchestrator:
        pass

    deps = AppDependencies(
        config_manager=config_manager,
        store=store,
        schema_manager=SchemaManager(),
        scheduler=CollectionScheduler(),
        scraper=FakeScraper(),
        orchestrator=_StubOrchestrator(),
    )
    app = create_app(dependencies=deps)
    return TestClient(app), deps


def _add_holding(store: DataStore, entity: str, stock_id: str, period=PERIOD_KEY):
    store.upsert_record(
        NormalizedRecord(
            source=SourceType.INDIVIDUAL,
            entity=entity,
            stock_id=stock_id,
            reporting_period=period,
        )
    )


def _seed_stock_prices(store: DataStore, stock_id, industry, prices):
    """Insert a Stock (with industry) and its PRICE_HISTORY points.

    ``prices`` is a list of ``(date, close)`` tuples; pass an empty list to
    create a stock with no price data (so picks on it are non-evaluable).
    """
    with Session(store.engine) as session:
        session.add(Stock(stock_id=stock_id, industry=industry))
        session.flush()
        for price_date, close in prices:
            session.add(
                PriceHistory(
                    stock_id=stock_id, price_date=price_date, close_price=close
                )
            )
        session.commit()


# ---------------------------------------------------------------------------
# industry-focus (Requirements 9.1, 9.2, 13.3)
# ---------------------------------------------------------------------------


def test_industry_focus_aggregates_counts(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed_stock_prices(deps.store, "TCS", "IT", [])
    _seed_stock_prices(deps.store, "INFY", "IT", [])
    _seed_stock_prices(deps.store, "HDFCBANK", "Banking", [])
    _add_holding(deps.store, "Rakesh", "TCS")
    _add_holding(deps.store, "Vijay", "INFY")
    _add_holding(deps.store, "Rakesh", "HDFCBANK")

    response = client.get("/api/analysis/industry-focus")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    counts = {c["industry"]: c["count"] for c in body["counts"]}
    assert counts == {"IT": 2, "Banking": 1}
    assert body["reporting_period"] is None
    assert body["message"] is None


def test_industry_focus_period_filter(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed_stock_prices(deps.store, "TCS", "IT", [])
    _seed_stock_prices(deps.store, "INFY", "IT", [])
    _add_holding(deps.store, "Rakesh", "TCS", period="2024-Q1")
    _add_holding(deps.store, "Vijay", "INFY", period="2024-Q2")

    response = client.get(
        "/api/analysis/industry-focus", params={"period": "2024-Q1"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["reporting_period"] == "2024-Q1"
    assert body["total"] == 1
    assert body["counts"] == [{"industry": "IT", "count": 1}]


def test_industry_focus_empty_has_message(tmp_path):
    client, _ = _build_app(tmp_path)
    response = client.get("/api/analysis/industry-focus")
    assert response.status_code == 200
    body = response.json()
    assert body["counts"] == []
    assert body["total"] == 0
    assert body["message"] is not None


def test_industry_focus_invalid_period_returns_400(tmp_path):
    client, _ = _build_app(tmp_path)
    response = client.get(
        "/api/analysis/industry-focus", params={"period": "not-a-period"}
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# success-rate (Requirements 10.1, 10.4, 13.3)
# ---------------------------------------------------------------------------


def test_success_rate_reports_rate_and_formula_parameters(tmp_path):
    # Use a known analysis config so the formula parameters are predictable.
    config = AppConfig(
        analysis=AnalysisConfig(
            holding_window_days=WINDOW_DAYS, positive_return_threshold=0.0
        )
    )
    client, deps = _build_app(tmp_path, config=config)

    # TCS: +20% over the window -> success. INFY: -10% -> not a success.
    # WIPRO: no price data -> excluded from the computation (Requirement 10.3).
    _seed_stock_prices(
        deps.store, "TCS", "IT", [(PUB_DATE, 100.0), (END_DATE, 120.0)]
    )
    _seed_stock_prices(
        deps.store, "INFY", "IT", [(PUB_DATE, 100.0), (END_DATE, 90.0)]
    )
    _seed_stock_prices(deps.store, "WIPRO", "IT", [])
    _add_holding(deps.store, "Rakesh", "TCS")
    _add_holding(deps.store, "Rakesh", "INFY")
    _add_holding(deps.store, "Rakesh", "WIPRO")

    response = client.get(
        "/api/analysis/success-rate", params={"superstar": "Rakesh"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["superstar"] == "Rakesh"
    assert body["evaluable_count"] == 2
    assert body["excluded_count"] == 1
    assert body["success_count"] == 1
    assert body["success_rate"] == 50.0
    # Formula parameters used must be surfaced (Requirements 10.4, 13.3).
    assert body["formula"]["positive_return_threshold"] == 0.0
    assert body["formula"]["holding_window_days"] == WINDOW_DAYS


def test_success_rate_no_evaluable_picks_has_message(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed_stock_prices(deps.store, "TCS", "IT", [])  # no price data
    _add_holding(deps.store, "Rakesh", "TCS")

    response = client.get(
        "/api/analysis/success-rate", params={"superstar": "Rakesh"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success_rate"] is None
    assert body["evaluable_count"] == 0
    assert body["excluded_count"] == 1
    assert body["message"] is not None
    # Formula parameters are still reported even with no evaluable picks.
    assert "positive_return_threshold" in body["formula"]
    assert "holding_window_days" in body["formula"]


# ---------------------------------------------------------------------------
# combinations (Requirements 11.1, 11.3, 13.3)
# ---------------------------------------------------------------------------


def test_combinations_ranks_and_reports_formula_parameters(tmp_path):
    config = AppConfig(
        analysis=AnalysisConfig(
            holding_window_days=WINDOW_DAYS, positive_return_threshold=0.0
        )
    )
    client, deps = _build_app(tmp_path, config=config)

    # Rakesh and Vijay both hold TCS (common, +20% -> success) and INFY
    # (common, -10% -> not success). Their only-shared picks make one
    # combination with two common picks.
    _seed_stock_prices(
        deps.store, "TCS", "IT", [(PUB_DATE, 100.0), (END_DATE, 120.0)]
    )
    _seed_stock_prices(
        deps.store, "INFY", "IT", [(PUB_DATE, 100.0), (END_DATE, 90.0)]
    )
    _add_holding(deps.store, "Rakesh", "TCS")
    _add_holding(deps.store, "Rakesh", "INFY")
    _add_holding(deps.store, "Vijay", "TCS")
    _add_holding(deps.store, "Vijay", "INFY")

    response = client.get(
        "/api/analysis/combinations",
        params={"superstars": ["Rakesh", "Vijay"], "min_common_picks": 2},
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["combinations"]) == 1
    entry = body["combinations"][0]
    assert sorted(entry["superstars"]) == ["Rakesh", "Vijay"]
    assert entry["common_pick_count"] == 2
    assert entry["evaluable_count"] == 2
    assert entry["success_count"] == 1
    assert entry["success_rate"] == 50.0
    # Formula parameters used (Requirement 13.3).
    assert body["formula"]["min_common_picks"] == 2
    assert body["formula"]["positive_return_threshold"] == 0.0
    assert body["formula"]["holding_window_days"] == WINDOW_DAYS


def test_combinations_min_common_picks_excludes(tmp_path):
    client, deps = _build_app(tmp_path)
    # Only TCS is common; INFY/WIPRO are each held by one investor.
    _seed_stock_prices(deps.store, "TCS", "IT", [])
    _seed_stock_prices(deps.store, "INFY", "IT", [])
    _seed_stock_prices(deps.store, "WIPRO", "IT", [])
    _add_holding(deps.store, "Rakesh", "TCS")
    _add_holding(deps.store, "Rakesh", "INFY")
    _add_holding(deps.store, "Vijay", "TCS")
    _add_holding(deps.store, "Vijay", "WIPRO")

    response = client.get(
        "/api/analysis/combinations",
        params={"superstars": ["Rakesh", "Vijay"], "min_common_picks": 2},
    )
    assert response.status_code == 200
    body = response.json()
    # Common picks = {TCS} (1) < min 2 -> excluded.
    assert body["combinations"] == []
    assert body["message"] is not None
    assert body["formula"]["min_common_picks"] == 2
