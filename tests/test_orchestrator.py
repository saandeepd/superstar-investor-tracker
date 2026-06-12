"""Unit tests for the CollectionOrchestrator core (spec task 13.1).

Covers the orchestrator's run-tracking, cadence skip, validation filtering, and
per-target failure-isolation behavior with a fake scraper and a real in-memory
DataStore. The dedicated property tests are tasks 13.2 / 13.3 and live
elsewhere; these are focused example/edge-case unit tests.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone

import pytest

from tracker.config import AppConfig, ValidationConfig
from tracker.models import RawRecord, SourceType, SuperstarCategory
from tracker.orchestrator import (
    BULK_BLOCK_TARGET,
    CollectionOrchestrator,
    RunState,
    SourceState,
)
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore

FIXED_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


class FakeScraper:
    """A configurable Scraper double.

    ``holdings`` maps a superstar target -> list of RawRecord to yield.
    ``failing`` is a set of targets for which collection raises (a terminal
    failure the orchestrator must isolate). ``calls`` records every target the
    orchestrator attempted, in order, so we can assert every target was
    processed.
    """

    def __init__(self, holdings=None, failing=None):
        self._holdings = holdings or {}
        self._failing = set(failing or ())
        self.calls: list[str] = []

    def collect_superstar_holdings(self, category, targets):
        for target in targets:
            self.calls.append(target)
            if target in self._failing:
                raise RuntimeError(f"profile unreachable: {target}")
            yield from self._holdings.get(target, [])

    def collect_bulk_block_deals(self):
        self.calls.append(BULK_BLOCK_TARGET)
        if BULK_BLOCK_TARGET in self._failing:
            raise RuntimeError("deals source unreachable")
        yield from self._holdings.get(BULK_BLOCK_TARGET, [])

    def collect_mutual_fund_holdings(self, targets):
        for target in targets:
            self.calls.append(target)
            if target in self._failing:
                raise RuntimeError(f"fund unreachable: {target}")
            yield from self._holdings.get(target, [])


def _holding(entity: str, stock_id: str, period: str = "2024-Q1") -> RawRecord:
    return RawRecord(
        source=SourceType.INDIVIDUAL,
        entity=entity,
        columns=OrderedDict(
            [("Stock", stock_id), ("Quarter", period), ("Qty", "100")]
        ),
        scraped_at=FIXED_NOW,
    )


def _make_store(tmp_path) -> DataStore:
    return DataStore(str(tmp_path / "tracker.db"))


def _orchestrator(store, scraper, *, config=None, target_provider=None):
    return CollectionOrchestrator(
        CollectionScheduler(),
        scraper,
        SchemaManager(),
        store,
        config or AppConfig(),
        target_provider=target_provider,
        clock=lambda: FIXED_NOW,
    )


# --- Run tracking -----------------------------------------------------------


def test_run_tracks_status_and_is_queryable_by_run_id(tmp_path):
    scraper = FakeScraper(
        holdings={
            "warren": [_holding("warren", "INFY"), _holding("warren", "TCS")],
            "raamdeo": [_holding("raamdeo", "HDFC")],
        }
    )
    orch = _orchestrator(
        store=_make_store(tmp_path),
        scraper=scraper,
        target_provider=lambda s: ["warren", "raamdeo"],
    )

    status = orch.run(SourceType.INDIVIDUAL, run_id="run-1")

    assert status.run_id == "run-1"
    assert status.state is RunState.COMPLETED
    assert orch.get_status("run-1") is status
    result = status.source_results["INDIVIDUAL"]
    assert result.state is SourceState.COLLECTED
    assert result.targets_processed == 2
    assert result.targets_succeeded == 2
    assert result.records_upserted == 3
    assert status.total_records == 3
    assert status.total_errors == 0


def test_get_status_unknown_run_returns_none(tmp_path):
    orch = _orchestrator(_make_store(tmp_path), FakeScraper())
    assert orch.get_status("nope") is None


def test_completion_timestamp_recorded_on_collection(tmp_path):
    store = _make_store(tmp_path)
    scraper = FakeScraper(holdings={"warren": [_holding("warren", "INFY")]})
    orch = _orchestrator(store, scraper, target_provider=lambda s: ["warren"])

    orch.run(SourceType.INDIVIDUAL, run_id="run-c")

    # The store round-trips timestamps as naive (SQLite); compare the instant.
    recorded = store.last_completion(SourceType.INDIVIDUAL)
    assert recorded.replace(tzinfo=timezone.utc) == FIXED_NOW


def test_records_are_persisted(tmp_path):
    store = _make_store(tmp_path)
    scraper = FakeScraper(
        holdings={"warren": [_holding("warren", "INFY"), _holding("warren", "TCS")]}
    )
    orch = _orchestrator(store, scraper, target_provider=lambda s: ["warren"])

    orch.run(SourceType.INDIVIDUAL, run_id="run-p")

    stored = store.query_holdings()
    assert {h.stock_id for h in stored} == {"INFY", "TCS"}


# --- Cadence skip -----------------------------------------------------------


def test_source_skipped_when_up_to_date(tmp_path):
    store = _make_store(tmp_path)
    # Record a completion at "now": the quarterly source is then current and a
    # forced refresh must still skip it.
    store.record_completion(SourceType.INDIVIDUAL, None, FIXED_NOW)
    scraper = FakeScraper(holdings={"warren": [_holding("warren", "INFY")]})
    orch = _orchestrator(store, scraper, target_provider=lambda s: ["warren"])

    status = orch.run(SourceType.INDIVIDUAL, force=True, run_id="run-skip")

    result = status.source_results["INDIVIDUAL"]
    assert result.state is SourceState.SKIPPED_UP_TO_DATE
    assert result.targets_processed == 0
    assert scraper.calls == []  # nothing was scraped
    assert store.query_holdings() == []


def test_source_collected_when_not_current(tmp_path):
    store = _make_store(tmp_path)
    # Last completed long ago => out of date => collect.
    store.record_completion(
        SourceType.INDIVIDUAL, None, datetime(2023, 1, 1, tzinfo=timezone.utc)
    )
    scraper = FakeScraper(holdings={"warren": [_holding("warren", "INFY")]})
    orch = _orchestrator(store, scraper, target_provider=lambda s: ["warren"])

    status = orch.run(SourceType.INDIVIDUAL, run_id="run-stale")

    assert status.source_results["INDIVIDUAL"].state is SourceState.COLLECTED
    assert scraper.calls == ["warren"]


# --- Validation filtering ---------------------------------------------------


def test_validation_mode_restricts_to_configured_subset(tmp_path):
    config = AppConfig(
        validation=ValidationConfig(
            enabled=True, superstar_subset=["warren", "raamdeo"]
        )
    )
    scraper = FakeScraper(
        holdings={name: [_holding(name, "INFY")] for name in ["warren", "raamdeo"]}
    )
    # Universe is broader than the subset; only subset targets must be collected.
    orch = _orchestrator(
        _make_store(tmp_path),
        scraper,
        config=config,
        target_provider=lambda s: ["warren", "raamdeo", "vijay", "porinju"],
    )

    status = orch.run(SourceType.INDIVIDUAL, validation=True, run_id="run-v")

    assert set(scraper.calls) == {"warren", "raamdeo"}
    assert status.source_results["INDIVIDUAL"].targets_processed == 2


def test_validation_mode_without_universe_uses_subset_directly(tmp_path):
    config = AppConfig(
        validation=ValidationConfig(enabled=True, mutual_fund_subset=["fund-a"])
    )
    scraper = FakeScraper(
        holdings={
            "fund-a": [
                RawRecord(
                    source=SourceType.MUTUAL_FUND,
                    entity="fund-a",
                    columns=OrderedDict([("Stock", "INFY"), ("Month", "2024-03")]),
                    scraped_at=FIXED_NOW,
                )
            ]
        }
    )
    orch = _orchestrator(_make_store(tmp_path), scraper, config=config)

    orch.run(SourceType.MUTUAL_FUND, validation=True, run_id="run-mf")

    assert scraper.calls == ["fund-a"]


def test_validation_mode_skips_bulk_block_deals(tmp_path):
    config = AppConfig(validation=ValidationConfig(enabled=True))
    scraper = FakeScraper()
    orch = _orchestrator(_make_store(tmp_path), scraper, config=config)

    status = orch.run(SourceType.BULK_BLOCK, validation=True, run_id="run-bb")

    result = status.source_results["BULK_BLOCK"]
    assert result.state is SourceState.SKIPPED_NOT_APPLICABLE
    assert scraper.calls == []


# --- Per-target failure isolation -------------------------------------------


def test_failure_is_isolated_and_every_target_processed(tmp_path):
    store = _make_store(tmp_path)
    scraper = FakeScraper(
        holdings={
            "warren": [_holding("warren", "INFY")],
            "good2": [_holding("good2", "TCS")],
        },
        failing={"broken"},
    )
    orch = _orchestrator(
        store,
        scraper,
        target_provider=lambda s: ["warren", "broken", "good2"],
    )

    status = orch.run(SourceType.INDIVIDUAL, run_id="run-iso")

    # Every target was attempted despite the failure in the middle.
    assert scraper.calls == ["warren", "broken", "good2"]
    result = status.source_results["INDIVIDUAL"]
    assert result.targets_processed == 3
    assert result.targets_succeeded == 2
    assert result.targets_failed == 1
    assert result.records_upserted == 2
    # One error recorded in status and one COLLECTION_ERRORS row persisted.
    assert len(result.errors) == 1
    assert result.errors[0].target == "broken"
    persisted = store.query_collection_errors("run-iso")
    assert len(persisted) == 1
    assert persisted[0].target == "broken"
    assert persisted[0].source == "INDIVIDUAL"
    # The run still completes and the source is marked collected.
    assert status.state is RunState.COMPLETED
    assert result.state is SourceState.COLLECTED
    # Records from the healthy targets were retained.
    assert {h.stock_id for h in store.query_holdings()} == {"INFY", "TCS"}


def test_error_count_equals_number_of_terminal_failures(tmp_path):
    store = _make_store(tmp_path)
    targets = ["a", "b", "c", "d"]
    scraper = FakeScraper(
        holdings={"a": [_holding("a", "INFY")], "c": [_holding("c", "TCS")]},
        failing={"b", "d"},
    )
    orch = _orchestrator(store, scraper, target_provider=lambda s: targets)

    status = orch.run(SourceType.INDIVIDUAL, run_id="run-count")

    result = status.source_results["INDIVIDUAL"]
    assert result.targets_failed == 2
    assert len(store.query_collection_errors("run-count")) == 2
    assert status.total_errors == 2


# --- Background execution ----------------------------------------------------


def test_start_runs_in_background_and_completes(tmp_path):
    store = _make_store(tmp_path)
    scraper = FakeScraper(holdings={"warren": [_holding("warren", "INFY")]})
    orch = _orchestrator(store, scraper, target_provider=lambda s: ["warren"])

    run_id = orch.start(SourceType.INDIVIDUAL, run_id="run-bg")
    # Status is queryable immediately, before the worker necessarily finishes.
    assert orch.get_status(run_id) is not None

    orch.join(run_id, timeout=5)
    status = orch.get_status(run_id)
    assert status.state is RunState.COMPLETED
    assert status.total_records == 1


# --- Multiple sources --------------------------------------------------------


def test_run_handles_multiple_sources(tmp_path):
    store = _make_store(tmp_path)
    scraper = FakeScraper(
        holdings={
            "warren": [_holding("warren", "INFY")],
            BULK_BLOCK_TARGET: [
                RawRecord(
                    source=SourceType.BULK_BLOCK,
                    entity="Trader X",
                    columns=OrderedDict(
                        [
                            ("Stock", "TCS"),
                            ("Client Name", "Trader X"),
                            ("Deal Type", "BUY"),
                            ("Quantity", "1000"),
                            ("Price", "3500"),
                            ("Date", "2024-05-01"),
                        ]
                    ),
                    scraped_at=FIXED_NOW,
                )
            ],
        }
    )
    orch = _orchestrator(
        store, scraper, target_provider=lambda s: ["warren"]
    )

    status = orch.run(
        [SourceType.INDIVIDUAL, SourceType.BULK_BLOCK], run_id="run-multi"
    )

    assert set(status.source_results) == {"INDIVIDUAL", "BULK_BLOCK"}
    assert status.source_results["INDIVIDUAL"].records_upserted == 1
    assert status.source_results["BULK_BLOCK"].records_upserted == 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
