"""Focused tests for the data-listing, enrichment, and config endpoints (task 14.2).

These exercise the endpoints through the FastAPI TestClient with a store wired
to a temp DB. Listing tests seed the store directly; the enrich test injects a
fake :class:`EnrichmentService` (no network); the config tests round-trip a
``PUT`` through the real :class:`ConfigManager`.

Covered behavior:
* ``GET /api/holdings|deals|funds`` return stored rows (incl. ``extra_columns``)
  and honor query filters (Requirements 13.2, 14.3),
* ``POST /api/enrich`` runs the enrichment service over the named (or all)
  stocks and returns the summary (Requirement 8.1),
* ``GET``/``PUT /api/config`` read and persist configuration (5.4, 14.1).
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

from tracker.api import create_app
from tracker.api.dependencies import AppDependencies
from tracker.config import AppConfig, ConfigManager
from tracker.enrichment.service import EnrichmentSummary
from tracker.models import NormalizedRecord, SourceType
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore


class FakeScraper:
    """Minimal Scraper stub; the data endpoints never invoke it."""

    def collect_superstar_holdings(self, category, targets):
        return iter(())

    def collect_bulk_block_deals(self):
        return iter(())

    def collect_mutual_fund_holdings(self, targets):
        return iter(())


class FakeEnrichmentService:
    """Records which stock_ids were enriched and returns a canned summary."""

    def __init__(self) -> None:
        self.enriched_ids: list[str] = []

    def enrich(self, stock_ids: list[str]) -> EnrichmentSummary:
        self.enriched_ids = list(stock_ids)
        summary = EnrichmentSummary()
        summary.enriched = len(stock_ids)
        return summary


def _build_app(tmp_path, *, enrichment_service=None, config=None):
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
        enrichment_service=enrichment_service,
    )
    app = create_app(dependencies=deps)
    return TestClient(app), deps


def _seed(store: DataStore) -> None:
    """Seed one holding, one deal, and one fund record."""
    store.upsert_record(
        NormalizedRecord(
            source=SourceType.INDIVIDUAL,
            entity="Rakesh",
            stock_id="TCS",
            reporting_period="2024-Q1",
            extra_columns={"Stock": "TCS", "Holding %": "5.2"},
            scraped_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
        )
    )
    store.upsert_record(
        NormalizedRecord(
            source=SourceType.INDIVIDUAL,
            entity="Vijay",
            stock_id="INFY",
            reporting_period="2024-Q1",
            extra_columns={"Stock": "INFY"},
        )
    )
    store.upsert_record(
        NormalizedRecord(
            source=SourceType.BULK_BLOCK,
            entity="SomeFund",
            stock_id="WIPRO",
            deal_type="BUY",
            quantity=1000.0,
            price=400.0,
            deal_date=date(2024, 5, 2),
            extra_columns={"Client Name": "SomeFund"},
        )
    )
    store.upsert_record(
        NormalizedRecord(
            source=SourceType.MUTUAL_FUND,
            entity="HDFC Top 100",
            stock_id="TCS",
            reporting_period="2024-03",
            extra_columns={"Holding Change": "1.5"},
        )
    )


def test_list_holdings_returns_seeded_rows_with_extra_columns(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed(deps.store)

    response = client.get("/api/holdings")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 2
    by_stock = {r["stock_id"]: r for r in rows}
    assert by_stock["TCS"]["entity"] == "Rakesh"
    assert by_stock["TCS"]["source"] == SourceType.INDIVIDUAL.value
    assert by_stock["TCS"]["reporting_period"] == "2024-Q1"
    assert by_stock["TCS"]["extra_columns"]["Holding %"] == "5.2"
    assert by_stock["TCS"]["scraped_at"] is not None


def test_list_holdings_honors_filters(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed(deps.store)

    response = client.get("/api/holdings", params={"entity": "Vijay"})
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    assert rows[0]["stock_id"] == "INFY"


def test_list_deals_returns_seeded_deal(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed(deps.store)

    response = client.get("/api/deals")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    deal = rows[0]
    assert deal["stock_id"] == "WIPRO"
    assert deal["deal_type"] == "BUY"
    assert deal["quantity"] == 1000.0
    assert deal["price"] == 400.0
    assert deal["deal_date"] == "2024-05-02"


def test_list_deals_filter_by_date(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed(deps.store)

    hit = client.get("/api/deals", params={"deal_date": "2024-05-02"})
    assert hit.status_code == 200
    assert len(hit.json()) == 1

    miss = client.get("/api/deals", params={"deal_date": "2024-05-03"})
    assert miss.status_code == 200
    assert miss.json() == []


def test_list_funds_returns_seeded_fund(tmp_path):
    client, deps = _build_app(tmp_path)
    _seed(deps.store)

    response = client.get("/api/funds")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    fund = rows[0]
    assert fund["fund_name"] == "HDFC Top 100"
    assert fund["stock_id"] == "TCS"
    assert fund["reporting_period"] == "2024-03"


def test_enrich_explicit_stock_ids(tmp_path):
    fake = FakeEnrichmentService()
    client, _ = _build_app(tmp_path, enrichment_service=fake)

    response = client.post("/api/enrich", json={"stock_ids": ["TCS", "INFY"]})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["enriched"] == 2
    assert fake.enriched_ids == ["TCS", "INFY"]


def test_enrich_all_stocks_when_none_specified(tmp_path):
    fake = FakeEnrichmentService()
    client, deps = _build_app(tmp_path, enrichment_service=fake)
    _seed(deps.store)

    response = client.post("/api/enrich", json={})
    assert response.status_code == 200
    # Distinct stock_ids across holdings/deals/funds: TCS, INFY, WIPRO.
    assert sorted(fake.enriched_ids) == ["INFY", "TCS", "WIPRO"]


def test_enrich_without_service_returns_503(tmp_path):
    client, _ = _build_app(tmp_path, enrichment_service=None)
    response = client.post("/api/enrich", json={"stock_ids": ["TCS"]})
    assert response.status_code == 503


def test_get_config_returns_defaults(tmp_path):
    client, _ = _build_app(tmp_path)
    response = client.get("/api/config")
    assert response.status_code == 200
    config = response.json()
    assert config["retry_policy"]["max_attempts"] == 3
    assert config["validation"]["enabled"] is False


def test_put_config_round_trips_and_persists(tmp_path):
    client, deps = _build_app(tmp_path)

    new_config = {
        "retry_policy": {"max_attempts": 7, "wait_seconds": 2.5},
        "validation": {"enabled": True, "superstar_subset": ["rakesh"]},
    }
    put = client.put("/api/config", json=new_config)
    assert put.status_code == 200
    returned = put.json()
    assert returned["retry_policy"]["max_attempts"] == 7
    assert returned["validation"]["enabled"] is True
    assert returned["validation"]["superstar_subset"] == ["rakesh"]

    # Persisted in memory and reflected by a subsequent GET.
    again = client.get("/api/config").json()
    assert again["retry_policy"]["max_attempts"] == 7
    assert deps.config_manager.config.retry_policy.max_attempts == 7
    # And persisted to disk.
    assert deps.config_manager.path.exists()
