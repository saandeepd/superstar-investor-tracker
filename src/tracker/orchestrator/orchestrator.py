"""Collection Orchestrator - drives a cadence-aware, failure-isolated run.

The :class:`CollectionOrchestrator` ties the deterministic and external-I/O
components together into a single **Collection_Run** identified by a ``run_id``
(design "Collection Orchestrator" and "Request / Collection Flow"):

1. For each requested source it consults the :class:`CollectionScheduler` using
   the source's last completion timestamp and the configured
   :class:`CadenceConfig`; a source the scheduler reports up to date is skipped
   (Requirement 4.1, and 4.2 via the scheduler's force reconciliation).
2. In **validation mode** the candidate targets for superstar and mutual-fund
   sources are restricted to the configured validation subset, so the set of
   collected targets is always a subset of that subset (Requirements 1.5, 3.3,
   14.2).
3. Each target is scraped, normalized, and upserted. A per-target failure is
   **isolated**: a ``COLLECTION_ERRORS`` row is recorded and the run continues
   with the remaining targets - no single failure aborts the run (Requirements
   1.6, 8.2).
4. When a source finishes collecting, its **completion timestamp** is recorded
   (Requirement 4.4).
5. The **actual** run status (per-source state, counts, and errors) is tracked
   and exposed by ``run_id`` while the run is in progress and after it finishes
   (Requirement 13.4).

A run executes as a background task via :meth:`CollectionOrchestrator.start`
(a daemon thread); the synchronous core :meth:`CollectionOrchestrator.run` is
exposed directly so the orchestration logic is deterministically testable
without threads.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Iterable, Sequence
from uuid import uuid4

from tracker.config import AppConfig
from tracker.models import RawRecord, SourceType, SuperstarCategory
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.scraper.base import Scraper
from tracker.store import DataStore

# Superstar holdings sources share the per-category scraper entry point.
_SUPERSTAR_SOURCES = frozenset(
    {SourceType.INDIVIDUAL, SourceType.INSTITUTIONAL, SourceType.FII}
)

# The single pseudo-target used for the bulk/block deals source, which has no
# per-entity targets to iterate.
BULK_BLOCK_TARGET = "bulk_block_deals"


# A provider of the candidate target universe for a source (e.g. all known
# superstars of a category). Returns an empty sequence when nothing is known.
TargetProvider = Callable[[SourceType], Sequence[str]]


class RunState(str, Enum):
    """The lifecycle state of a Collection_Run."""

    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"


class SourceState(str, Enum):
    """The outcome state of a single source within a run."""

    PENDING = "PENDING"
    COLLECTED = "COLLECTED"
    SKIPPED_UP_TO_DATE = "SKIPPED_UP_TO_DATE"
    SKIPPED_NOT_APPLICABLE = "SKIPPED_NOT_APPLICABLE"


@dataclass
class TargetError:
    """A single isolated per-target failure recorded during a run."""

    target: str
    message: str


@dataclass
class SourceResult:
    """The actual per-source progress/outcome within a Collection_Run.

    Counts are mutated live as targets are processed so a poller sees the real
    state (Requirement 13.4). ``errors`` lists the isolated per-target failures
    (Requirements 1.6, 8.2); ``targets_failed`` always equals ``len(errors)``.
    """

    source: SourceType
    state: SourceState = SourceState.PENDING
    reason: str = ""
    targets_processed: int = 0
    targets_succeeded: int = 0
    targets_failed: int = 0
    records_upserted: int = 0
    errors: list[TargetError] = field(default_factory=list)
    completed_at: datetime | None = None


@dataclass
class RunStatus:
    """The actual, queryable status of a Collection_Run (Requirement 13.4)."""

    run_id: str
    sources: list[SourceType]
    validation: bool
    force: bool
    state: RunState = RunState.RUNNING
    started_at: datetime | None = None
    finished_at: datetime | None = None
    source_results: dict[str, SourceResult] = field(default_factory=dict)

    @property
    def total_records(self) -> int:
        """Total records upserted across every source in the run."""
        return sum(r.records_upserted for r in self.source_results.values())

    @property
    def total_errors(self) -> int:
        """Total isolated per-target failures across every source."""
        return sum(r.targets_failed for r in self.source_results.values())

    @property
    def is_running(self) -> bool:
        return self.state is RunState.RUNNING


class CollectionOrchestrator:
    """Runs cadence-aware, validation-filtered, failure-isolated collection.

    Parameters
    ----------
    scheduler:
        Decides per source whether collection is needed (cadence + force).
    scraper:
        The :class:`~tracker.scraper.base.Scraper` producing ``RawRecord`` rows.
    schema_manager:
        Normalizes raw rows into ``NormalizedRecord`` for persistence.
    store:
        The :class:`~tracker.store.DataStore` for upserts, completion
        timestamps, and collection-error recording.
    config:
        The :class:`~tracker.config.AppConfig` supplying the cadence offsets and
        the validation subsets.
    target_provider:
        Optional callable returning the candidate target universe for a source.
        Required for full (non-validation) collection of superstar/fund sources;
        in validation mode it merely restricts the configured subset further.
    clock:
        Injectable ``now`` source (defaults to UTC ``datetime.now``) so cadence
        decisions and completion timestamps are deterministic in tests.
    """

    def __init__(
        self,
        scheduler: CollectionScheduler,
        scraper: Scraper,
        schema_manager: SchemaManager,
        store: DataStore,
        config: AppConfig,
        *,
        target_provider: TargetProvider | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._scheduler = scheduler
        self._scraper = scraper
        self._schema = schema_manager
        self._store = store
        self._config = config
        self._target_provider = target_provider
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._runs: dict[str, RunStatus] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    # -- Public API ----------------------------------------------------------

    def run(
        self,
        sources: SourceType | Iterable[SourceType],
        *,
        validation: bool = False,
        force: bool = False,
        run_id: str | None = None,
    ) -> RunStatus:
        """Execute a Collection_Run synchronously and return its final status.

        This is the testable core used directly by tests and indirectly by
        :meth:`start`. The run is registered before execution so it is queryable
        by ``run_id`` throughout.
        """
        run_id = run_id or uuid4().hex
        self._init_status(run_id, sources, validation, force)
        return self._execute(run_id, validation, force)

    def start(
        self,
        sources: SourceType | Iterable[SourceType],
        *,
        validation: bool = False,
        force: bool = False,
        run_id: str | None = None,
    ) -> str:
        """Launch a Collection_Run as a background task and return its ``run_id``.

        The run is registered (state ``RUNNING``) before the worker thread
        starts, so :meth:`get_status` returns a valid status immediately. The
        thread is a daemon so it never blocks process shutdown.
        """
        run_id = run_id or uuid4().hex
        self._init_status(run_id, sources, validation, force)
        thread = threading.Thread(
            target=self._run_in_background,
            args=(run_id, validation, force),
            name=f"collection-run-{run_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[run_id] = thread
        thread.start()
        return run_id

    def get_status(self, run_id: str) -> RunStatus | None:
        """Return the actual status for ``run_id`` (``None`` if unknown)."""
        with self._lock:
            return self._runs.get(run_id)

    def join(self, run_id: str, timeout: float | None = None) -> None:
        """Wait for a background run to finish (used by tests)."""
        with self._lock:
            thread = self._threads.get(run_id)
        if thread is not None:
            thread.join(timeout)

    # -- Run lifecycle -------------------------------------------------------

    def _init_status(
        self,
        run_id: str,
        sources: SourceType | Iterable[SourceType],
        validation: bool,
        force: bool,
    ) -> RunStatus:
        resolved = self._normalize_sources(sources)
        status = RunStatus(
            run_id=run_id,
            sources=resolved,
            validation=validation,
            force=force,
            state=RunState.RUNNING,
            started_at=self._clock(),
        )
        with self._lock:
            self._runs[run_id] = status
        return status

    def _run_in_background(
        self, run_id: str, validation: bool, force: bool
    ) -> None:
        try:
            self._execute(run_id, validation, force)
        except Exception:  # noqa: BLE001 - a run must always reach COMPLETED
            status = self._runs.get(run_id)
            if status is not None:
                with self._lock:
                    status.state = RunState.COMPLETED
                    status.finished_at = self._clock()

    def _execute(self, run_id: str, validation: bool, force: bool) -> RunStatus:
        status = self._runs[run_id]
        for source in status.sources:
            result = SourceResult(source=source)
            with self._lock:
                status.source_results[source.value] = result
            self._run_source(run_id, source, validation, force, result)
        with self._lock:
            status.state = RunState.COMPLETED
            status.finished_at = self._clock()
        return status

    def _run_source(
        self,
        run_id: str,
        source: SourceType,
        validation: bool,
        force: bool,
        result: SourceResult,
    ) -> None:
        # Validation mode does not apply to bulk/block deals (no subset exists),
        # so the source is skipped rather than collected at full scale.
        if validation and source is SourceType.BULK_BLOCK:
            result.state = SourceState.SKIPPED_NOT_APPLICABLE
            result.reason = (
                "Bulk/block deals have no validation subset; skipped in "
                "validation mode."
            )
            return

        last = self._store.last_completion(source)
        now = self._clock()
        decision = self._scheduler.needs_collection(
            source, self._align_tz(last, now), now, self._config.cadence, force
        )
        result.reason = decision.reason

        if not decision.should_collect:
            result.state = SourceState.SKIPPED_UP_TO_DATE
            return

        for target in self._resolve_targets(source, validation):
            self._process_target(run_id, source, target, result)

        # Per-source completion timestamp (Requirement 4.4). Recorded once the
        # source's targets have all been processed (successes and isolated
        # failures alike), so cadence reflects that a run completed.
        completion = self._clock()
        try:
            self._store.record_completion(source, None, completion)
            result.completed_at = completion
        except Exception:  # noqa: BLE001 - retention failure must not abort run
            pass
        result.state = SourceState.COLLECTED

    def _process_target(
        self,
        run_id: str,
        source: SourceType,
        target: str,
        result: SourceResult,
    ) -> None:
        """Scrape -> normalize -> upsert one target, isolating any failure.

        Any exception raised while collecting, normalizing, or persisting the
        target is caught: a ``COLLECTION_ERRORS`` row is recorded and the run
        continues with the next target (Requirements 1.6, 8.2). Records upserted
        before a mid-target failure are retained.
        """
        result.targets_processed += 1
        try:
            upserted = 0
            for raw in self._collect_target(source, target):
                normalized = self._schema.normalize(raw)
                self._store.upsert_record(normalized)
                upserted += 1
            result.records_upserted += upserted
            result.targets_succeeded += 1
        except Exception as exc:  # noqa: BLE001 - record-and-continue by design
            message = f"{type(exc).__name__}: {exc}"
            result.targets_failed += 1
            result.errors.append(TargetError(target=target, message=message))
            self._safe_record_error(run_id, source, target, message)

    def _safe_record_error(
        self, run_id: str, source: SourceType, target: str, message: str
    ) -> None:
        """Persist a collection error, never letting recording abort the run."""
        try:
            self._store.record_collection_error(run_id, source, target, message)
        except Exception:  # noqa: BLE001 - error recording is best-effort
            pass

    def _collect_target(
        self, source: SourceType, target: str
    ) -> Iterable[RawRecord]:
        """Invoke the source-appropriate scraper entry point for one target."""
        if source in _SUPERSTAR_SOURCES:
            category = SuperstarCategory[source.name]
            return self._scraper.collect_superstar_holdings(category, [target])
        if source is SourceType.MUTUAL_FUND:
            return self._scraper.collect_mutual_fund_holdings([target])
        if source is SourceType.BULK_BLOCK:
            return self._scraper.collect_bulk_block_deals()
        raise ValueError(f"Unsupported source type for collection: {source!r}")

    # -- Target resolution (validation filtering) ----------------------------

    def _resolve_targets(self, source: SourceType, validation: bool) -> list[str]:
        """Resolve the targets to collect for ``source``.

        In validation mode the result is restricted to the configured subset
        for the source (intersected with the candidate universe when one is
        available), guaranteeing the collected targets are a subset of the
        configured subset (Requirements 1.5, 3.3, 14.2). Outside validation mode
        the full candidate universe (from ``target_provider``) is collected.
        Bulk/block deals have a single pseudo-target.
        """
        if source is SourceType.BULK_BLOCK:
            return [BULK_BLOCK_TARGET]

        universe = self._universe(source)
        if validation:
            subset = self._validation_subset(source)
            if universe is None:
                return list(subset)
            universe_set = set(universe)
            return [t for t in subset if t in universe_set]
        return list(universe) if universe is not None else []

    def _universe(self, source: SourceType) -> list[str] | None:
        if self._target_provider is None:
            return None
        return list(self._target_provider(source))

    def _validation_subset(self, source: SourceType) -> list[str]:
        validation = self._config.validation
        if source is SourceType.MUTUAL_FUND:
            return list(validation.mutual_fund_subset)
        if source in _SUPERSTAR_SOURCES:
            return list(validation.superstar_subset)
        return []

    @staticmethod
    def _normalize_sources(
        sources: SourceType | Iterable[SourceType],
    ) -> list[SourceType]:
        if isinstance(sources, SourceType):
            return [sources]
        return list(sources)

    @staticmethod
    def _align_tz(
        last: datetime | None, now: datetime
    ) -> datetime | None:
        """Align a stored timestamp's tz-awareness to ``now`` for comparison.

        The Data_Store persists completion timestamps through SQLite, which
        strips ``tzinfo`` and returns naive datetimes. The cadence ``now`` may be
        tz-aware, so a direct comparison would raise. Since recorded completions
        are clock values (UTC), this attaches/removes ``now``'s tzinfo as needed
        so the scheduler compares like-for-like, without shifting the instant.
        """
        if last is None:
            return None
        last_aware = last.tzinfo is not None
        now_aware = now.tzinfo is not None
        if last_aware == now_aware:
            return last
        if now_aware:
            return last.replace(tzinfo=now.tzinfo)
        return last.replace(tzinfo=None)


__all__ = [
    "CollectionOrchestrator",
    "RunStatus",
    "RunState",
    "SourceResult",
    "SourceState",
    "TargetError",
    "TargetProvider",
    "BULK_BLOCK_TARGET",
]
