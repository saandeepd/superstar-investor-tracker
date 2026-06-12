"""Property-based test for the validation subset (spec task 13.2).

Feature: superstar-investor-tracker, Property 4: Collection respects the
validation subset - *For any* configured validation subset and *any* universe
of candidate targets, a validation-mode Collection_Run collects data only for
targets contained in the configured subset (the set of collected targets is a
subset of the configured subset).

**Validates: Requirements 1.5, 3.3, 14.2**
"""

from __future__ import annotations

import tempfile
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from tracker.config import AppConfig, ValidationConfig
from tracker.models import RawRecord, SourceType
from tracker.orchestrator import CollectionOrchestrator, SourceState
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore

# A fixed clock keeps cadence decisions deterministic; with a fresh DB per
# example the source has no prior completion, so the scheduler always collects.
FIXED_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

# A shared name pool so generated universes and subsets can overlap, be
# disjoint, or be subset/superset of one another across examples.
NAME_POOL = [
    "warren",
    "raamdeo",
    "vijay",
    "porinju",
    "rakesh",
    "ashish",
    "fund-a",
    "fund-b",
    "fund-c",
]


class FakeScraper:
    """A Scraper double recording every target the orchestrator attempts.

    ``calls`` is the ordered list of targets actually scraped - the proxy for
    "collected targets". A record is yielded per target so the run also exercises
    normalization and persistence.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []

    def collect_superstar_holdings(self, category, targets):
        for target in targets:
            self.calls.append(target)
            yield _holding(SourceType.INDIVIDUAL, target)

    def collect_mutual_fund_holdings(self, targets):
        for target in targets:
            self.calls.append(target)
            yield _holding(SourceType.MUTUAL_FUND, target)

    def collect_bulk_block_deals(self):  # pragma: no cover - unused here
        return iter(())


def _holding(source: SourceType, entity: str) -> RawRecord:
    if source is SourceType.MUTUAL_FUND:
        columns = OrderedDict([("Stock", "INFY"), ("Month", "2024-03")])
    else:
        columns = OrderedDict([("Stock", "INFY"), ("Quarter", "2024-Q1")])
    return RawRecord(
        source=source, entity=entity, columns=columns, scraped_at=FIXED_NOW
    )


_names = st.lists(st.sampled_from(NAME_POOL), max_size=len(NAME_POOL), unique=True)


@settings(max_examples=100, deadline=None)
@given(
    source=st.sampled_from([SourceType.INDIVIDUAL, SourceType.MUTUAL_FUND]),
    universe=_names,
    subset=_names,
    provide_universe=st.booleans(),
)
def test_validation_mode_collects_only_subset(
    source, universe, subset, provide_universe
):
    """Validation-mode collection never scrapes a target outside the subset."""
    if source is SourceType.MUTUAL_FUND:
        validation = ValidationConfig(enabled=True, mutual_fund_subset=list(subset))
    else:
        validation = ValidationConfig(enabled=True, superstar_subset=list(subset))
    config = AppConfig(validation=validation)

    scraper = FakeScraper()
    target_provider = (lambda s: list(universe)) if provide_universe else None

    with tempfile.TemporaryDirectory() as tmp:
        store = DataStore(str(Path(tmp) / "tracker.db"))
        orch = CollectionOrchestrator(
            CollectionScheduler(),
            scraper,
            SchemaManager(),
            store,
            config,
            target_provider=target_provider,
            clock=lambda: FIXED_NOW,
        )

        status = orch.run(source, validation=True, run_id="prop-run")

    collected = set(scraper.calls)
    subset_set = set(subset)

    # Core property: collected targets are a subset of the configured subset.
    assert collected <= subset_set

    # When a universe is provided, collection is further restricted to it, so
    # the collected targets fall within universe ∩ subset.
    if provide_universe:
        assert collected <= (set(universe) & subset_set)

    # No target is scraped more than once.
    assert len(scraper.calls) == len(collected)

    # The source is collected (cadence allows it: no prior completion).
    result = status.source_results[source.value]
    assert result.state is SourceState.COLLECTED
    assert result.targets_processed == len(collected)
