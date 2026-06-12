"""Focused tests for the collection and run-status endpoints (task 14.1).

These exercise ``POST /api/collect`` and ``GET /api/runs/{run_id}`` through the
FastAPI TestClient with an orchestrator wired to a temp DB and a fake scraper,
so a run actually executes end-to-end without a browser or network.

Covered behavior:
* starting a run returns a ``run_id`` with HTTP 202 (Requirements 13.1, 14.2),
* the status endpoint reflects the *actual* orchestrator state and counts
  (Requirement 13.4),
* validation mode restricts collection to the configured subset (Requirement
  14.2),
* unknown runs are 404 and unknown sources are 400.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from tracker.api import create_app
from tracker.api.dependencies import AppDependencies
from tracker.config import (
    AppConfig,
    ConfigManager,
    RetryPolicy,
    ValidationConfig,
)
from tracker.models import RawRecord, SourceType, SuperstarCategory
from tracker.orchestrator import CollectionOrchestrator
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore


class FakeScraper:
    """A deterministic in-memory Scraper for the API tests.

    Yields one holding RawRecord per ``(target, stock)`` pair for superstar
    sources and records which targets it was asked to collect, so a test can
    assert validation-subset filtering. ``fail_targets`` lets a target raise to
    exercise failure isolation surfaced through the status endpoint.
    """

    def __init__(self, stocks_per_target: int = 2, fail_targets: set[str] | None = None):
        self._stocks_per_target = stocks_per_target
        self._fail_targets = fail_targets or set()
        self.collected_targets: list[str] = []

    def collect_superstar_holdings(
        self, category: SuperstarCategory, targets: list[str]
    ):
        for target in targets:
            self.collected_targets.append(target)
            if target in self._fail_targets:
                raise RuntimeError(f"boom collecting {target}")
            for i in range(self._stocks_per_target):
                yield RawRecord(
                    source=category.source_type,
                    entity=target,
                    columns=OrderedDict(
                        [
                            ("Stock", f"{target}-STOCK-{i}"),
                            ("Quarter", "2024-Q1"),
                        ]
                    ),
                    scraped_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
                )

    def collect_bulk_block_deals(self):
        return iter(())

    def collect_mutual_fund_holdings(self, targets: list[str]):
        return iter(())


def _build_app(
    tmp_path,
    *,
    scraper: FakeScraper,
    config: AppConfig | None = None,
    target_provider=None,
):
    """Wire an orchestrator over a temp DB and return (TestClient, deps)."""
    config = config or AppConfig()
    config_manager = ConfigManager(tmp_path / "config.yaml")
    config_manager.update(config)

    store = DataStore(str(tmp_path / "tracker.db"))
    schema_manager = SchemaManager()
    scheduler = CollectionScheduler()
    orchestrator = CollectionOrchestrator(
        scheduler,
        scraper,
        schema_manager,
        store,
        config_manager.config,
        target_provider=target_provider,
    )
    deps = AppDependencies(
        config_manager=config_manager,
        store=store,
        schema_manager=schema_manager,
        scheduler=scheduler,
        scraper=scraper,
        orchestrator=orchestrator,
    )
    app = create_app(dependencies=deps)
    return TestClient(app), deps


def _poll_until_complete(client: TestClient, run_id: str, timeout: float = 5.0):
    """Poll the status endpoint until the run reports COMPLETED."""
    deadline = time.time() + timeout
    payload = None
    while time.time() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        payload = response.json()
        if payload["state"] == "COMPLETED":
            return payload
        time.sleep(0.02)
    raise AssertionError(f"run did not complete in time; last status: {payload}")


def test_collect_starts_run_and_status_reflects_results(tmp_path):
    """POST /api/collect returns a run_id (202) and status shows real counts."""
    scraper = FakeScraper(stocks_per_target=2)
    client, _ = _build_app(
        tmp_path,
        scraper=scraper,
        target_provider=lambda source: ["alpha", "beta"],
    )

    response = client.post("/api/collect", json={"source": "individual"})
    assert response.status_code == 202
    body = response.json()
    run_id = body["run_id"]
    assert run_id
    assert body["source"] == SourceType.INDIVIDUAL.value

    status = _poll_until_complete(client, run_id)
    assert status["run_id"] == run_id
    assert status["validation"] is False
    assert status["sources"] == [SourceType.INDIVIDUAL.value]

    source_result = status["source_results"][SourceType.INDIVIDUAL.value]
    assert source_result["state"] == "COLLECTED"
    assert source_result["targets_processed"] == 2
    assert source_result["targets_succeeded"] == 2
    assert source_result["records_upserted"] == 4
    assert status["total_records"] == 4
    assert status["total_errors"] == 0
    assert sorted(scraper.collected_targets) == ["alpha", "beta"]


def test_collect_validation_mode_restricts_to_subset(tmp_path):
    """Validation mode collects only the configured validation subset (14.2)."""
    scraper = FakeScraper(stocks_per_target=1)
    config = AppConfig(
        validation=ValidationConfig(
            enabled=True, superstar_subset=["only-this-one"]
        )
    )
    client, _ = _build_app(
        tmp_path,
        scraper=scraper,
        config=config,
        target_provider=lambda source: ["only-this-one", "other", "another"],
    )

    response = client.post(
        "/api/collect", json={"source": "individual", "validation": True}
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]

    status = _poll_until_complete(client, run_id)
    assert status["validation"] is True
    result = status["source_results"][SourceType.INDIVIDUAL.value]
    assert result["targets_processed"] == 1
    assert scraper.collected_targets == ["only-this-one"]


def test_status_reports_isolated_target_failure(tmp_path):
    """A failing target is isolated and surfaced in the run status (13.4)."""
    scraper = FakeScraper(stocks_per_target=1, fail_targets={"beta"})
    client, _ = _build_app(
        tmp_path,
        scraper=scraper,
        target_provider=lambda source: ["alpha", "beta"],
    )

    run_id = client.post("/api/collect", json={"source": "individual"}).json()[
        "run_id"
    ]
    status = _poll_until_complete(client, run_id)

    result = status["source_results"][SourceType.INDIVIDUAL.value]
    assert result["targets_processed"] == 2
    assert result["targets_succeeded"] == 1
    assert result["targets_failed"] == 1
    assert status["total_errors"] == 1
    assert result["errors"][0]["target"] == "beta"
    assert "boom" in result["errors"][0]["message"]


def test_unknown_run_id_returns_404(tmp_path):
    client, _ = _build_app(tmp_path, scraper=FakeScraper())
    response = client.get("/api/runs/does-not-exist")
    assert response.status_code == 404


def test_unknown_source_returns_400(tmp_path):
    client, _ = _build_app(tmp_path, scraper=FakeScraper())
    response = client.post("/api/collect", json={"source": "not-a-source"})
    assert response.status_code == 400


def test_create_app_requires_dependencies_or_db_path():
    with pytest.raises(ValueError):
        create_app()
