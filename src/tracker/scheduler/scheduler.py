"""Collection_Scheduler - cadence-aware collection decisions.

The scheduler answers a single question: given when a source was last collected
and the source's Publication_Cadence, does it need fresh collection now? The
decision is a pure function of (source, last completion, now, cadence, force):

* Superstar holdings (INDIVIDUAL / INSTITUTIONAL / FII) publish **quarterly + a
  lag** (default 11 days after quarter end).
* Mutual fund holdings publish **monthly + a lag** (default 11 days after month
  end).
* Bulk/block deals publish **end-of-day** (the most recent market close).

Stored data is *current* when ``last_completed_at`` is at or after the
publication moment of the most recently published period for that source. The
scheduler COLLECTs when the data is not current and SKIPs (up to date) when it
is. A forced refresh never overrides genuinely up-to-date data: when the source
is current, the decision is ``SKIP_UP_TO_DATE`` even under ``force`` (the
explicit reconciliation of Requirements 4.2 and 4.3).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from tracker.config import CadenceConfig
from tracker.models import CollectionDecision, SourceType

# Source types whose holdings publish on the quarterly cadence.
_QUARTERLY_SOURCES = frozenset(
    {SourceType.INDIVIDUAL, SourceType.INSTITUTIONAL, SourceType.FII}
)

# The market close that defines "end-of-day" for bulk/block deals. The Indian
# exchanges (NSE/BSE) close at 15:30 IST; deals are published after this. Held
# as a module constant because the cadence config models only publication lags.
MARKET_CLOSE = time(15, 30)


def _quarter_end(year: int, quarter: int) -> date:
    """Last calendar day of the given quarter."""
    end_month = quarter * 3
    if end_month == 12:
        return date(year, 12, 31)
    return date(year, end_month + 1, 1) - timedelta(days=1)


def _month_end(year: int, month: int) -> date:
    """Last calendar day of the given month."""
    if month == 12:
        first_of_next = date(year + 1, 1, 1)
    else:
        first_of_next = date(year, month + 1, 1)
    return first_of_next - timedelta(days=1)


def _at_midnight(day: date, reference: datetime) -> datetime:
    """A datetime at the start of ``day``, matching ``reference``'s tz-awareness."""
    return datetime.combine(day, time.min, tzinfo=reference.tzinfo)


def _most_recent_quarterly_publication(now: datetime, lag_days: int) -> datetime:
    """Publication moment of the most recently published quarter at/just before ``now``.

    A quarter's data becomes available ``lag_days`` after the quarter ends. The
    most recently published quarter is the one whose publication moment is the
    latest that is still at or before ``now``.
    """
    candidates = [
        _at_midnight(_quarter_end(year, quarter) + timedelta(days=lag_days), now)
        for year in (now.year - 1, now.year)
        for quarter in (1, 2, 3, 4)
    ]
    return max(pub for pub in candidates if pub <= now)


def _most_recent_monthly_publication(now: datetime, lag_days: int) -> datetime:
    """Publication moment of the most recently published month at/just before ``now``."""
    candidates = [
        _at_midnight(_month_end(year, month) + timedelta(days=lag_days), now)
        for year in (now.year - 1, now.year)
        for month in range(1, 13)
    ]
    return max(pub for pub in candidates if pub <= now)


def _most_recent_eod_publication(now: datetime, market_close: time) -> datetime:
    """Most recent end-of-day (market close) moment at/just before ``now``.

    If ``now`` is at or after today's market close, today's close is the most
    recent EOD; otherwise the previous day's close is.
    """
    todays_close = datetime.combine(now.date(), market_close, tzinfo=now.tzinfo)
    if now >= todays_close:
        return todays_close
    return datetime.combine(now.date() - timedelta(days=1), market_close, tzinfo=now.tzinfo)


class CollectionScheduler:
    """Decides whether a source needs collection based on its Publication_Cadence."""

    def needs_collection(
        self,
        source: SourceType,
        last_completed_at: datetime | None,
        now: datetime,
        cadence: CadenceConfig,
        force: bool,
    ) -> CollectionDecision:
        """Decide whether ``source`` should be collected now.

        Returns ``CollectionDecision.collect(...)`` when the stored data is not
        current relative to the source's cadence (Requirements 4.1, 4.3), and
        ``CollectionDecision.skip_up_to_date(...)`` when it is current - including
        when a forced refresh is requested (Requirement 4.2).
        """
        if last_completed_at is None:
            return CollectionDecision.collect(
                f"No prior collection recorded for {source.value}; collecting initial data."
            )

        publication = self._publication_moment(source, now, cadence)
        is_current = last_completed_at >= publication
        force_note = " (forced refresh requested)" if force else ""

        if is_current:
            return CollectionDecision.skip_up_to_date(
                f"{source.value} is up to date: last collected {last_completed_at.isoformat()} "
                f"is at or after the latest publication {publication.isoformat()}.{force_note}"
            )

        return CollectionDecision.collect(
            f"{source.value} is out of date: last collected {last_completed_at.isoformat()} "
            f"precedes the latest publication {publication.isoformat()}.{force_note}"
        )

    @staticmethod
    def _publication_moment(
        source: SourceType, now: datetime, cadence: CadenceConfig
    ) -> datetime:
        """The publication moment of the most recent period for ``source``."""
        if source in _QUARTERLY_SOURCES:
            return _most_recent_quarterly_publication(
                now, cadence.superstar_holdings_lag_days
            )
        if source is SourceType.MUTUAL_FUND:
            return _most_recent_monthly_publication(now, cadence.mutual_fund_lag_days)
        if source is SourceType.BULK_BLOCK:
            return _most_recent_eod_publication(now, MARKET_CLOSE)
        raise ValueError(f"Unsupported source type for cadence decision: {source!r}")
