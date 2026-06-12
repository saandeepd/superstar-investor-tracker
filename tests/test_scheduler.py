"""Unit tests for the Collection_Scheduler cadence decision logic.

These verify specific examples and edge cases for ``needs_collection`` across
the three cadences (quarterly superstar holdings, monthly mutual funds,
end-of-day deals) and the force-vs-up-to-date reconciliation. The property test
that exercises the full input space lives in task 6.2.
"""

from __future__ import annotations

from datetime import datetime, time

import pytest

from tracker.config import CadenceConfig
from tracker.models import CollectionAction, SourceType
from tracker.scheduler import CollectionScheduler


@pytest.fixture
def scheduler() -> CollectionScheduler:
    return CollectionScheduler()


@pytest.fixture
def cadence() -> CadenceConfig:
    return CadenceConfig()


def test_no_prior_collection_always_collects(scheduler, cadence):
    decision = scheduler.needs_collection(
        SourceType.INDIVIDUAL,
        last_completed_at=None,
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.COLLECT


def test_no_prior_collection_collects_even_without_force(scheduler, cadence):
    decision = scheduler.needs_collection(
        SourceType.BULK_BLOCK,
        last_completed_at=None,
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=True,
    )
    assert decision.should_collect


# --- Quarterly superstar holdings -----------------------------------------

# On 2024-05-01, the most recently published quarter is 2024-Q1
# (ends 2024-03-31, published 2024-04-11 with default 11-day lag).


def test_quarterly_current_skips(scheduler, cadence):
    # Collected after the Q1 publication date -> up to date.
    decision = scheduler.needs_collection(
        SourceType.INSTITUTIONAL,
        last_completed_at=datetime(2024, 4, 15, 9, 0),
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE


def test_quarterly_stale_collects(scheduler, cadence):
    # Collected before the Q1 publication date -> stale.
    decision = scheduler.needs_collection(
        SourceType.FII,
        last_completed_at=datetime(2024, 4, 5, 9, 0),
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.COLLECT


def test_quarterly_exactly_at_publication_is_current(scheduler, cadence):
    # last_completed_at == publication moment (midnight 2024-04-11) -> current.
    decision = scheduler.needs_collection(
        SourceType.INDIVIDUAL,
        last_completed_at=datetime(2024, 4, 11, 0, 0),
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE


# --- Monthly mutual funds --------------------------------------------------

# On 2024-05-20, the most recently published month is 2024-04
# (ends 2024-04-30, published 2024-05-11 with default 11-day lag).


def test_monthly_current_skips(scheduler, cadence):
    decision = scheduler.needs_collection(
        SourceType.MUTUAL_FUND,
        last_completed_at=datetime(2024, 5, 12, 9, 0),
        now=datetime(2024, 5, 20, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE


def test_monthly_stale_collects(scheduler, cadence):
    decision = scheduler.needs_collection(
        SourceType.MUTUAL_FUND,
        last_completed_at=datetime(2024, 5, 1, 9, 0),
        now=datetime(2024, 5, 20, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.COLLECT


# --- Bulk/block deals (end-of-day) -----------------------------------------


def test_deals_collected_after_close_is_current(scheduler, cadence):
    # now is after today's 15:30 close; collected at 16:00 today -> current.
    decision = scheduler.needs_collection(
        SourceType.BULK_BLOCK,
        last_completed_at=datetime(2024, 5, 20, 16, 0),
        now=datetime(2024, 5, 20, 18, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE


def test_deals_collected_before_close_is_stale(scheduler, cadence):
    # now is after today's close, but last collection was before it -> stale.
    decision = scheduler.needs_collection(
        SourceType.BULK_BLOCK,
        last_completed_at=datetime(2024, 5, 20, 10, 0),
        now=datetime(2024, 5, 20, 18, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.COLLECT


def test_deals_before_todays_close_uses_prior_day(scheduler, cadence):
    # now is before today's close, so the latest EOD is yesterday's close.
    # Collected yesterday evening -> current.
    decision = scheduler.needs_collection(
        SourceType.BULK_BLOCK,
        last_completed_at=datetime(2024, 5, 19, 16, 0),
        now=datetime(2024, 5, 20, 9, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE


# --- Force vs up-to-date reconciliation (Requirements 4.2 / 4.3) -----------


def test_force_does_not_override_up_to_date(scheduler, cadence):
    # Current data + force -> still SKIP (force never overrides up-to-date).
    decision = scheduler.needs_collection(
        SourceType.INSTITUTIONAL,
        last_completed_at=datetime(2024, 4, 15, 9, 0),
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=True,
    )
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE


def test_force_collects_when_stale(scheduler, cadence):
    decision = scheduler.needs_collection(
        SourceType.FII,
        last_completed_at=datetime(2024, 4, 5, 9, 0),
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=True,
    )
    assert decision.action is CollectionAction.COLLECT


def test_force_and_no_force_agree_on_decision(scheduler, cadence):
    # The decision is a pure function of currentness; force never changes it.
    args = dict(
        source=SourceType.MUTUAL_FUND,
        last_completed_at=datetime(2024, 5, 1, 9, 0),
        now=datetime(2024, 5, 20, 12, 0),
        cadence=cadence,
    )
    assert (
        scheduler.needs_collection(force=False, **args).action
        is scheduler.needs_collection(force=True, **args).action
    )


def test_custom_lag_changes_currentness(scheduler):
    # With a 20-day lag, Q1 publishes 2024-04-20; a 2024-04-15 collection is stale.
    cadence = CadenceConfig(superstar_holdings_lag_days=20)
    decision = scheduler.needs_collection(
        SourceType.INDIVIDUAL,
        last_completed_at=datetime(2024, 4, 15, 9, 0),
        now=datetime(2024, 5, 1, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.COLLECT


def test_year_boundary_quarterly_uses_prior_year_q4(scheduler, cadence):
    # On 2024-01-05, the latest published quarter is 2023-Q3 (published 2023-10-11);
    # 2023-Q4 (ends 2023-12-31) publishes 2024-01-11, not yet available.
    decision = scheduler.needs_collection(
        SourceType.INDIVIDUAL,
        last_completed_at=datetime(2023, 10, 15, 9, 0),
        now=datetime(2024, 1, 5, 12, 0),
        cadence=cadence,
        force=False,
    )
    assert decision.action is CollectionAction.SKIP_UP_TO_DATE
