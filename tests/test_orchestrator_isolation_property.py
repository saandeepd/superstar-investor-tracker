"""Property test for orchestrator per-target failure isolation (task 13.3).

Feature: superstar-investor-tracker, Property 5: Failures are isolated and
every target is processed.

**Property 5: Failures are isolated and every target is processed**

*For any* sequence of per-target outcomes (success, terminal failure after
retry exhaustion, or no-data), every target is processed, each failure is
recorded as an error, and no failure prevents processing of subsequent
targets; the number of recorded errors equals the number of terminal failures.

**Validates: Requirements 1.6, 8.2, 8.3**

Strategy
--------
We generate a list of uniquely-named targets each labeled ``success``,
``fail``, or ``nodata``:

* ``success`` targets yield one or more ``RawRecord`` rows,
* ``nodata`` targets yield zero records without raising (not a failure),
* ``fail`` targets raise a ``RuntimeError`` (a terminal failure the
  orchestrator must isolate by recording a ``COLLECTION_ERRORS`` row and
  continuing).

The :class:`FailureScraper` records every target it is asked to collect, in
order, so we can assert that every generated target was processed regardless of
where failures occur in the sequence. Each example runs against a fresh temp
DataStore, a fixed clock, and no prior completion (so collection proceeds), for
the ``INDIVIDUAL`` source in non-validation mode.
"""

from __future__ import annotations

import tempfile
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from tracker.config import AppConfig
from tracker.models import RawRecord, SourceType
from tracker.orchestrator import CollectionOrchestrator, RunState, SourceState
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore

FIXED_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

# The three per-target outcomes Property 5 ranges over.
_OUTCOMES = ("success", "fail", "nodata")


class FailureScraper:
    """A Scraper double whose per-target behavior is data-driven.

    ``outcomes`` maps a target name to one of ``success`` / ``fail`` /
    ``nodata``. ``records`` maps a ``success`` target to the ``RawRecord`` rows
    it yields. Every collected target is appended to ``calls`` in order so the
    test can assert that no failure short-circuits later targets.
    """

    def __init__(self, outcomes, records):
        self._outcomes = outcomes
        self._records = records
        self.calls: list[str] = []

    def collect_superstar_holdings(self, category, targets):
        for target in targets:
            self.calls.append(target)
            if self._outcomes[target] == "fail":
                raise RuntimeError(f"profile unreachable: {target}")
            # success -> yield its records; nodata -> yield nothing.
            yield from self._records.get(target, [])

    def collect_mutual_fund_holdings(self, targets):  # pragma: no cover
        raise AssertionError("mutual-fund collection not exercised by Property 5")

    def collect_bulk_block_deals(self):  # pragma: no cover
        raise AssertionError("bulk/block collection not exercised by Property 5")


def _holding(entity: str, stock_id: str) -> RawRecord:
    return RawRecord(
        source=SourceType.INDIVIDUAL,
        entity=entity,
        columns=OrderedDict(
            [("Stock", stock_id), ("Quarter", "2024-Q1"), ("Qty", "100")]
        ),
        scraped_at=FIXED_NOW,
    )


# A target is a unique name plus its outcome; we also size how many records a
# success target yields so we can assert record persistence comes only from
# successes.
_target_plans = st.lists(
    st.tuples(
        st.text(
            alphabet="abcdefghijklmnopqrstuvwxyz0123456789",
            min_size=1,
            max_size=8,
        ),
        st.sampled_from(_OUTCOMES),
        st.integers(min_value=1, max_value=3),
    ),
    min_size=0,
    max_size=12,
    unique_by=lambda plan: plan[0],
)


@settings(deadline=None)
@given(plans=_target_plans)
def test_failures_are_isolated_and_every_target_processed(plans):
    targets = [name for name, _outcome, _n in plans]
    outcomes = {name: outcome for name, outcome, _n in plans}

    records: dict[str, list[RawRecord]] = {}
    expected_stock_ids: set[str] = set()
    for name, outcome, count in plans:
        if outcome == "success":
            recs = [_holding(name, f"{name}-STK{i}") for i in range(count)]
            records[name] = recs
            expected_stock_ids.update(r.columns["Stock"] for r in recs)

    fail_targets = [n for n, o in outcomes.items() if o == "fail"]
    success_targets = [n for n, o in outcomes.items() if o == "success"]
    nodata_targets = [n for n, o in outcomes.items() if o == "nodata"]

    scraper = FailureScraper(outcomes, records)

    with tempfile.TemporaryDirectory() as tmp:
        store = DataStore(str(Path(tmp) / "tracker.db"))
        orch = CollectionOrchestrator(
            CollectionScheduler(),
            scraper,
            SchemaManager(),
            store,
            AppConfig(),
            target_provider=lambda s: targets,
            clock=lambda: FIXED_NOW,
        )

        run_id = "run-prop5"
        status = orch.run(SourceType.INDIVIDUAL, run_id=run_id)

        # Every target was processed, in order: no failure prevents processing
        # of subsequent targets.
        assert scraper.calls == targets

        result = status.source_results["INDIVIDUAL"]
        assert status.state is RunState.COMPLETED
        # The run reaches COLLECTED even when some/all targets failed.
        assert result.state is SourceState.COLLECTED
        assert result.targets_processed == len(targets)

        # Each terminal failure is recorded exactly once; no-data is not a
        # failure. The recorded-error count equals the number of failures.
        assert result.targets_failed == len(fail_targets)
        assert len(result.errors) == len(fail_targets)
        assert {e.target for e in result.errors} == set(fail_targets)

        # Successes and no-data both count as succeeded (no-data is not a
        # failure - Requirement 8.3).
        assert result.targets_succeeded == len(success_targets) + len(
            nodata_targets
        )
        assert (
            result.targets_processed
            == result.targets_succeeded + result.targets_failed
        )

        # The persisted COLLECTION_ERRORS rows match the failures exactly.
        persisted = store.query_collection_errors(run_id)
        assert len(persisted) == len(fail_targets)
        assert {e.target for e in persisted} == set(fail_targets)
        assert all(e.source == "INDIVIDUAL" for e in persisted)

        # Records are persisted only from success targets (nodata/fail yield
        # nothing persisted).
        stored_ids = {h.stock_id for h in store.query_holdings()}
        assert stored_ids == expected_stock_ids
