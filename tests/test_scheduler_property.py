"""Property test for the Collection_Scheduler cadence decision (task 6.2).

**Property 6: Cadence decision is correct for all currentness/force combinations**

*For any* last-completion timestamp, current time, cadence configuration, and
force flag, the scheduler decides SKIP_UP_TO_DATE when the stored data is
current relative to the source's Publication_Cadence (including when a forced
refresh is requested), and decides COLLECT when the stored data is not current.

**Validates: Requirements 4.1, 4.2, 4.3**

Strategy
--------
For each cadence (quarterly superstar holdings, monthly mutual funds, and
end-of-day bulk/block deals) we generate a ``now`` and the relevant cadence
lag, then derive the *publication moment* of the most recently published period
**independently** of the scheduler (an oracle built from ``calendar`` rather
than the scheduler's own helpers). ``last_completed_at`` is then generated on
either side of that publication moment, which fixes the expected currentness:
current (``>= publication``) must SKIP, otherwise COLLECT. We assert the
decision matches for both force values and that force never changes it.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tracker.config import CadenceConfig
from tracker.models import CollectionAction, SourceType
from tracker.scheduler import CollectionScheduler
from tracker.scheduler.scheduler import MARKET_CLOSE

SCHEDULER = CollectionScheduler()

_QUARTERLY_SOURCES = (
    SourceType.INDIVIDUAL,
    SourceType.INSTITUTIONAL,
    SourceType.FII,
)


# --- Independent publication-moment oracle ---------------------------------
#
# Built from calendar.monthrange rather than the scheduler's private helpers so
# the test is a genuine cross-check, not a restatement of the implementation.


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _quarter_end(year: int, quarter: int) -> date:
    return _month_end(year, quarter * 3)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min)


def oracle_quarterly_publication(now: datetime, lag_days: int) -> datetime:
    """Latest quarter publication moment at or before ``now``."""
    candidates = [
        _midnight(_quarter_end(year, quarter) + timedelta(days=lag_days))
        for year in (now.year - 1, now.year)
        for quarter in (1, 2, 3, 4)
    ]
    return max(pub for pub in candidates if pub <= now)


def oracle_monthly_publication(now: datetime, lag_days: int) -> datetime:
    """Latest month publication moment at or before ``now``."""
    candidates = [
        _midnight(_month_end(year, month) + timedelta(days=lag_days))
        for year in (now.year - 1, now.year)
        for month in range(1, 13)
    ]
    return max(pub for pub in candidates if pub <= now)


def oracle_eod_publication(now: datetime) -> datetime:
    """Most recent market close (end-of-day) at or before ``now``."""
    todays_close = datetime.combine(now.date(), MARKET_CLOSE)
    if now >= todays_close:
        return todays_close
    return datetime.combine(now.date() - timedelta(days=1), MARKET_CLOSE)


# --- Generators ------------------------------------------------------------

_NOW = st.datetimes(
    min_value=datetime(2021, 1, 1),
    max_value=datetime(2029, 12, 31, 23, 59, 59),
)
_LAG = st.integers(min_value=0, max_value=60)

# Offsets (in seconds) used to place last_completed_at on either side of the
# publication moment. Boundary values (-1, 0, +1 second, +/- a day) are mixed
# in explicitly so the exact "current iff >= publication" edge is exercised.
_OFFSET_SECONDS = st.one_of(
    st.sampled_from([-86400, -1, 0, 1, 86400]),
    st.integers(min_value=-400 * 86400, max_value=400 * 86400),
)


def _expected_action(last_completed_at: datetime, publication: datetime) -> CollectionAction:
    if last_completed_at >= publication:
        return CollectionAction.SKIP_UP_TO_DATE
    return CollectionAction.COLLECT


def _assert_decision_matches(
    source: SourceType,
    last_completed_at: datetime,
    now: datetime,
    cadence: CadenceConfig,
    publication: datetime,
) -> None:
    """The decision matches expected currentness for both force values."""
    expected = _expected_action(last_completed_at, publication)
    decision_unforced = SCHEDULER.needs_collection(
        source, last_completed_at, now, cadence, force=False
    )
    decision_forced = SCHEDULER.needs_collection(
        source, last_completed_at, now, cadence, force=True
    )

    assert decision_unforced.action is expected
    # Force never changes a genuinely up-to-date / out-of-date decision (4.2/4.3).
    assert decision_forced.action is expected
    assert decision_forced.action is decision_unforced.action


# --- Quarterly superstar holdings (INDIVIDUAL / INSTITUTIONAL / FII) --------


@given(
    source=st.sampled_from(_QUARTERLY_SOURCES),
    now=_NOW,
    lag=_LAG,
    offset=_OFFSET_SECONDS,
)
def test_quarterly_cadence_decision(source, now, lag, offset):
    cadence = CadenceConfig(superstar_holdings_lag_days=lag)
    publication = oracle_quarterly_publication(now, lag)
    last_completed_at = publication + timedelta(seconds=offset)
    _assert_decision_matches(source, last_completed_at, now, cadence, publication)


# --- Monthly mutual fund holdings ------------------------------------------


@given(now=_NOW, lag=_LAG, offset=_OFFSET_SECONDS)
def test_monthly_cadence_decision(now, lag, offset):
    cadence = CadenceConfig(mutual_fund_lag_days=lag)
    publication = oracle_monthly_publication(now, lag)
    last_completed_at = publication + timedelta(seconds=offset)
    _assert_decision_matches(
        SourceType.MUTUAL_FUND, last_completed_at, now, cadence, publication
    )


# --- End-of-day bulk/block deals -------------------------------------------


@given(now=_NOW, offset=_OFFSET_SECONDS)
def test_eod_cadence_decision(now, offset):
    cadence = CadenceConfig()
    publication = oracle_eod_publication(now)
    last_completed_at = publication + timedelta(seconds=offset)
    _assert_decision_matches(
        SourceType.BULK_BLOCK, last_completed_at, now, cadence, publication
    )


# --- No prior completion always collects, regardless of force --------------


@given(
    source=st.sampled_from(list(SourceType)),
    now=_NOW,
    force=st.booleans(),
)
def test_no_prior_completion_always_collects(source, now, force):
    decision = SCHEDULER.needs_collection(
        source, last_completed_at=None, now=now, cadence=CadenceConfig(), force=force
    )
    assert decision.action is CollectionAction.COLLECT
