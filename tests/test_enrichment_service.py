"""Unit tests for the Enrichment_Service per-stock outcome branches.

These cover the graceful-degradation branches of
:meth:`tracker.enrichment.service.EnrichmentService.enrich` using a fake
provider (driving success / no-data / always-raises behavior) and a fake store
that records ``attach_enrichment`` and ``record_enrichment_error`` calls. The
Retry_Handler runs with an injected recording sleep so exhausted-retry paths
never block.

Requirements:
- 8.2: a terminal per-stock failure records an enrichment error and the batch
  continues with the remaining stocks.
- 8.3: a no-data lookup marks the stock ``no_data``, is treated as completed
  (not an error), and records no enrichment error.
"""

from __future__ import annotations

import pytest

from tracker.config import RetryPolicy
from tracker.enrichment.provider import StockInfo, SymbolMapper
from tracker.enrichment.service import (
    EnrichmentService,
    EnrichmentStatus,
)
from tracker.retry import RetryHandler


class _RecordingSleep:
    """Captures sleep durations without blocking (keeps retries fast)."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


class _FakeProvider:
    """A ``PriceDataProvider`` whose ``get_stock_info`` is scripted per symbol.

    ``behaviors`` maps a Yahoo symbol to either a callable taking the symbol and
    returning a ``StockInfo``/``None``, or a raisable exception instance/class.
    Records every queried symbol in ``calls`` so we can assert the provider was
    re-invoked across retries.
    """

    def __init__(self, behaviors: dict[str, object]) -> None:
        self._behaviors = behaviors
        self.calls: list[str] = []

    def get_stock_info(self, symbol: str) -> StockInfo | None:
        self.calls.append(symbol)
        behavior = self._behaviors.get(symbol)
        if isinstance(behavior, BaseException):
            raise behavior
        if isinstance(behavior, type) and issubclass(behavior, BaseException):
            raise behavior(symbol)
        if callable(behavior):
            return behavior(symbol)
        return behavior  # StockInfo or None

    def get_price_history(self, symbol, start, end):  # pragma: no cover - unused
        return []


class _FakeStore:
    """Records ``attach_enrichment`` and ``record_enrichment_error`` calls."""

    def __init__(self) -> None:
        self.attached: list[tuple[str, object]] = []
        self.errors: list[tuple[str, str]] = []

    def attach_enrichment(self, stock_id: str, data) -> None:
        self.attached.append((stock_id, data))

    def record_enrichment_error(self, stock_id: str, message: str) -> None:
        self.errors.append((stock_id, message))


def _service(
    behaviors: dict[str, object],
    *,
    max_attempts: int = 3,
) -> tuple[EnrichmentService, _FakeProvider, _FakeStore]:
    provider = _FakeProvider(behaviors)
    store = _FakeStore()
    retry = RetryHandler(
        RetryPolicy(max_attempts=max_attempts, wait_seconds=0.0),
        sleep=_RecordingSleep(),
    )
    # A predictable mapper so behaviors can be keyed by the resolved symbol.
    mapper = SymbolMapper()
    service = EnrichmentService(provider, store, retry, mapper=mapper)
    return service, provider, store


def _populated(symbol: str) -> StockInfo:
    return StockInfo(symbol=symbol, name="Acme Ltd", industry="Widgets")


# --- success branch -------------------------------------------------------


def test_success_branch_caches_payload_and_counts_enriched():
    service, _provider, store = _service({"AAA.NS": _populated})

    summary = service.enrich(["AAA"])

    assert summary.enriched == 1
    assert summary.no_data == 0
    assert summary.errors == 0
    # attach_enrichment was called once with an ENRICHED payload carrying info.
    assert len(store.attached) == 1
    stock_id, data = store.attached[0]
    assert stock_id == "AAA"
    assert data.status is EnrichmentStatus.ENRICHED
    assert data.info is not None and data.info.name == "Acme Ltd"
    # No error recorded on the success path.
    assert store.errors == []


# --- no-data branch (Requirement 8.3) ------------------------------------


def test_no_data_branch_when_provider_returns_none():
    service, _provider, store = _service({"BBB.NS": None})

    summary = service.enrich(["BBB"])

    assert summary.no_data == 1
    assert summary.enriched == 0
    assert summary.errors == 0
    # Treated as completed (enriched + no_data), not an error.
    assert summary.completed == 1
    # Cached as NO_DATA with no info, and NO enrichment error recorded (Req 8.3).
    assert len(store.attached) == 1
    _stock_id, data = store.attached[0]
    assert data.status is EnrichmentStatus.NO_DATA
    assert data.info is None
    assert store.errors == []


def test_no_data_branch_when_provider_returns_empty_stockinfo():
    # An all-None StockInfo is "empty" and must be handled as no-data.
    empty = StockInfo(symbol="CCC.NS")
    service, _provider, store = _service({"CCC.NS": empty})

    summary = service.enrich(["CCC"])

    assert summary.no_data == 1
    assert summary.errors == 0
    _stock_id, data = store.attached[0]
    assert data.status is EnrichmentStatus.NO_DATA
    assert store.errors == []


# --- error-after-retry branch (Requirement 8.2) --------------------------


def test_error_after_retry_records_error_once_and_counts_error():
    service, provider, store = _service(
        {"DDD.NS": RuntimeError("boom")}, max_attempts=3
    )

    summary = service.enrich(["DDD"])

    assert summary.errors == 1
    assert summary.enriched == 0
    assert summary.no_data == 0
    # The provider was retried up to the configured attempt count.
    assert provider.calls == ["DDD.NS", "DDD.NS", "DDD.NS"]
    # record_enrichment_error called exactly once; nothing cached.
    assert len(store.errors) == 1
    assert store.errors[0][0] == "DDD"
    assert "boom" in store.errors[0][1]
    assert store.attached == []


def test_error_branch_continues_to_next_stock():
    # First stock always fails; second succeeds. Processing must not abort.
    service, _provider, store = _service(
        {"DDD.NS": RuntimeError("boom"), "AAA.NS": _populated}
    )

    summary = service.enrich(["DDD", "AAA"])

    assert summary.errors == 1
    assert summary.enriched == 1
    # The succeeding stock after the failure was still cached.
    assert [sid for sid, _ in store.attached] == ["AAA"]
    assert [sid for sid, _ in store.errors] == ["DDD"]


# --- mixed batch ----------------------------------------------------------


def test_mixed_batch_counts_sum_to_total_and_land_in_right_buckets():
    behaviors = {
        "AAA.NS": _populated,           # enriched
        "BBB.NS": None,                 # no_data
        "DDD.NS": RuntimeError("boom"), # error
        "EEE.NS": _populated,           # enriched
    }
    service, _provider, store = _service(behaviors)

    stock_ids = ["AAA", "BBB", "DDD", "EEE"]
    summary = service.enrich(stock_ids)

    # Counts are mutually exclusive and sum to the total processed.
    assert summary.enriched == 2
    assert summary.no_data == 1
    assert summary.errors == 1
    assert summary.total == len(stock_ids)

    # Each stock landed in the correct bucket, in processing order.
    by_stock = {d.stock_id: d.status for d in summary.details}
    assert by_stock == {
        "AAA": EnrichmentStatus.ENRICHED,
        "BBB": EnrichmentStatus.NO_DATA,
        "DDD": EnrichmentStatus.ERROR,
        "EEE": EnrichmentStatus.ENRICHED,
    }
    # details preserve processing order.
    assert [d.stock_id for d in summary.details] == stock_ids

    # Store interactions reflect the buckets: two enriched + one no_data cached,
    # one error recorded; the failing stock did not abort the later success.
    assert [sid for sid, _ in store.attached] == ["AAA", "BBB", "EEE"]
    assert [sid for sid, _ in store.errors] == ["DDD"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
