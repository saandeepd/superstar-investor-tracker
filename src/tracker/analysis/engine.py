"""Analysis_Engine - analytical computations over stored records.

The engine reads Holding_Records (and, in later tasks, enriched price data) from
the Data_Store and computes the explicit analytics defined in the design:
industry focus, investor success rate, and investor-combination success rate.

:meth:`AnalysisEngine.industry_focus` (task 10.1), the success-rate analytics
(:meth:`AnalysisEngine.pick_return` and
:meth:`AnalysisEngine.investor_success_rate`, task 10.3), and combination
analysis (:meth:`AnalysisEngine.combination_success_rate`, task 10.5) are
implemented here.

The engine is constructed with a SQLAlchemy :class:`~sqlalchemy.Engine` or an
open :class:`~sqlalchemy.orm.Session`. It queries HOLDINGS joined to STOCKS so
the industry of each holding comes from the stock's ``industry`` field, and
reads PRICE_HISTORY to evaluate the return of each pick.

Pick-return / start-date convention
------------------------------------
The design defines a pick's return as ``(P_end - P_start) / P_start`` where
``P_start`` is the close price on/after the reporting period's *publication
date* and ``P_end`` is the price at ``P_start_date + holding_window_days``.
Because the analytics receive only an :class:`AnalysisConfig`, this engine
derives the publication date pragmatically and self-containedly as
``period_end_date + PUBLICATION_LAG_DAYS`` (11 days, matching the default
publication lag the Collection_Scheduler uses). Concretely:

- ``P_start`` is the *earliest available* close price whose date is on/after the
  derived publication date (so weekends/holidays with no quote roll forward to
  the next available trading day).
- ``P_end`` is the *earliest available* close price whose date is on/after
  ``P_start_date + holding_window_days`` (where ``P_start_date`` is the actual
  date of the ``P_start`` quote).
- A pick is **evaluable** only when both ``P_start`` and ``P_end`` exist and
  ``P_start`` is non-zero (so the return is well defined). Otherwise the pick is
  **excluded** and counted separately (Requirement 10.3).
"""

from __future__ import annotations

import calendar
from contextlib import contextmanager
from datetime import date, timedelta
from itertools import combinations
from typing import Iterator

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from tracker.config import AnalysisConfig
from tracker.models import (
    CombinationEntry,
    CombinationResult,
    IndustryCount,
    IndustryFocusResult,
    ReportingPeriod,
    SuccessRateResult,
)
from tracker.store import Holding, PriceHistory, Stock

# Bucket label for stocks whose industry is missing/blank/unknown.
UNKNOWN_INDUSTRY = "Unknown"

# Publication lag applied to a reporting period's end date to derive the date
# from which P_start is sought. Mirrors the Collection_Scheduler's default
# publication lag (quarterly/monthly + 11 days) so the two stay consistent.
PUBLICATION_LAG_DAYS = 11


class AnalysisEngine:
    """Computes analytical results from the Data_Store.

    Accepts either a SQLAlchemy :class:`~sqlalchemy.Engine` (the engine opens a
    short-lived session per query) or an already-open
    :class:`~sqlalchemy.orm.Session` (used directly, e.g. in tests). All
    analytics are read-only.
    """

    def __init__(self, session_or_engine: Engine | Session) -> None:
        if isinstance(session_or_engine, Session):
            self._session: Session | None = session_or_engine
            self._engine: Engine | None = None
        elif isinstance(session_or_engine, Engine):
            self._session = None
            self._engine = session_or_engine
        else:  # pragma: no cover - defensive guard
            raise TypeError(
                "AnalysisEngine requires a SQLAlchemy Engine or Session, "
                f"got {type(session_or_engine)!r}"
            )

    @contextmanager
    def _session_scope(self) -> Iterator[Session]:
        """Yield a session: the injected one, or a short-lived one per engine."""
        if self._session is not None:
            yield self._session
        else:
            assert self._engine is not None
            with Session(self._engine) as session:
                yield session

    def industry_focus(
        self, period: ReportingPeriod | None = None
    ) -> IndustryFocusResult:
        """Aggregate holdings by industry (Requirements 9.1, 9.2, 9.3).

        Joins HOLDINGS to STOCKS and counts holdings per industry. Stocks whose
        industry is missing or blank are grouped under ``"Unknown"``. When a
        ``period`` is supplied, only holdings whose ``reporting_period`` matches
        the period's canonical key are counted (Requirement 9.2). If no holdings
        pass the filter, an empty result is returned with an explanatory message
        (Requirement 9.3).

        Counts are returned ordered by count descending, then industry name
        ascending, so the result is deterministic.
        """
        period_key = period.key if period is not None else None

        with self._session_scope() as session:
            query = session.query(Holding.stock_id, Stock.industry).join(
                Stock, Holding.stock_id == Stock.stock_id
            )
            if period_key is not None:
                query = query.filter(Holding.reporting_period == period_key)
            rows = query.all()

        if not rows:
            return IndustryFocusResult(
                counts=[],
                reporting_period=period_key,
                message=self._empty_message(period_key),
            )

        tallies: dict[str, int] = {}
        for _stock_id, industry in rows:
            label = self._industry_label(industry)
            tallies[label] = tallies.get(label, 0) + 1

        counts = [
            IndustryCount(industry=industry, count=count)
            for industry, count in sorted(
                tallies.items(), key=lambda item: (-item[1], item[0])
            )
        ]
        return IndustryFocusResult(counts=counts, reporting_period=period_key)

    # ------------------------------------------------------------------
    # Success-rate analysis (task 10.3)
    # ------------------------------------------------------------------

    @staticmethod
    def pick_return(p_start: float, p_end: float) -> float:
        """Return of a single pick: ``(P_end - P_start) / P_start``.

        This is the explicit "Pick Return" formula from the design. The caller
        must ensure ``p_start`` is non-zero; the success-rate computation treats
        a zero/absent ``P_start`` as a non-evaluable pick rather than calling
        this with an undefined denominator.
        """
        return (p_end - p_start) / p_start

    @staticmethod
    def _is_success(return_value: float, positive_return_threshold: float) -> bool:
        """A pick succeeds when its return meets the configured threshold."""
        return return_value >= positive_return_threshold

    def investor_success_rate(
        self, superstar: str, cfg: AnalysisConfig
    ) -> SuccessRateResult:
        """Compute a Superstar's stock-pick success rate (Requirement 10).

        Evaluates each of the superstar's Holding_Records as a pick. Using
        enriched PRICE_HISTORY data, a pick is *evaluable* only when both
        ``P_start`` and ``P_end`` are available (see the module docstring for
        the start-date / publication-date convention); picks lacking the
        required price data are excluded and counted separately (Requirement
        10.3). A pick is a *success* when its
        :meth:`pick_return` meets ``cfg.positive_return_threshold``.

        ``success_rate`` is ``100 * successes / evaluable`` when there is at
        least one evaluable pick, otherwise ``None`` ("no evaluable picks").
        The result always reports the evaluable/excluded/success counts and the
        ``positive_return_threshold`` and ``holding_window_days`` used
        (Requirement 10.4).
        """
        threshold = cfg.positive_return_threshold
        window_days = cfg.holding_window_days

        with self._session_scope() as session:
            holdings = (
                session.query(Holding.stock_id, Holding.reporting_period)
                .filter(Holding.entity == superstar)
                .all()
            )
            price_index = self._load_price_index(
                session, [stock_id for stock_id, _ in holdings]
            )

        evaluable_count = 0
        success_count = 0
        excluded_count = 0

        for stock_id, period_key in holdings:
            prices = price_index.get(stock_id, [])
            start_date = self._period_publication_date(period_key)
            resolved = (
                self._resolve_pick_prices(prices, start_date, window_days)
                if start_date is not None
                else None
            )
            if resolved is None:
                excluded_count += 1
                continue
            p_start, p_end = resolved
            evaluable_count += 1
            if self._is_success(self.pick_return(p_start, p_end), threshold):
                success_count += 1

        if evaluable_count > 0:
            success_rate: float | None = 100.0 * success_count / evaluable_count
            message: str | None = None
        else:
            success_rate = None
            message = (
                f"No evaluable picks for {superstar!r}: "
                f"{excluded_count} pick(s) lacked the price data required to "
                "evaluate a return."
            )

        return SuccessRateResult(
            superstar=superstar,
            success_rate=success_rate,
            evaluable_count=evaluable_count,
            excluded_count=excluded_count,
            success_count=success_count,
            positive_return_threshold=threshold,
            holding_window_days=window_days,
            message=message,
        )

    # ------------------------------------------------------------------
    # Combination analysis (task 10.5)
    # ------------------------------------------------------------------

    def combination_success_rate(
        self,
        superstars: list[str],
        cfg: AnalysisConfig,
        min_common_picks: int | None = None,
    ) -> CombinationResult:
        """Success rate of investor combinations' common picks (Requirement 11).

        Evaluates *every* combination of size >= 2 drawn from ``superstars``.
        For a combination ``C`` the **common picks** are the stocks held by
        *every* member of ``C`` -- the set intersection of the members' held
        ``stock_id`` sets (Requirement 11.1). Each common pick is evaluated once
        using the *earliest available* ``P_start`` among the members (the
        earliest reporting-period publication date any member held that stock
        under), and counts as a *success* when its :meth:`pick_return` meets
        ``cfg.positive_return_threshold``.

        ``combo_success_rate`` is ``100 * successes / evaluable_common`` when at
        least one common pick is evaluable (has the required price data),
        otherwise ``None``. Common picks lacking price data are not evaluable
        and do not count toward the rate, mirroring the per-investor success
        rate.

        When ``min_common_picks`` is supplied, combinations whose common-pick
        count is below the minimum are excluded (Requirement 11.3). The
        surviving combinations are returned ranked by ``success_rate``
        descending (Requirement 11.2); combinations with an undefined rate
        (no evaluable common pick) sort last, with deterministic tie-breaking.
        """
        threshold = cfg.positive_return_threshold
        window_days = cfg.holding_window_days

        unique_superstars = list(dict.fromkeys(superstars))

        # Map each superstar to {stock_id -> earliest publication start_date}
        # for the stock under any of their reporting periods. Stocks whose
        # period key is missing/unparseable yield no start date and so can never
        # be evaluable, but the stock is still part of the "held" set for
        # intersection purposes.
        holdings_by_star: dict[str, dict[str, date | None]] = {}
        all_stock_ids: set[str] = set()

        with self._session_scope() as session:
            for star in unique_superstars:
                rows = (
                    session.query(Holding.stock_id, Holding.reporting_period)
                    .filter(Holding.entity == star)
                    .all()
                )
                starts: dict[str, date | None] = {}
                for stock_id, period_key in rows:
                    all_stock_ids.add(stock_id)
                    start_date = self._period_publication_date(period_key)
                    if stock_id not in starts:
                        starts[stock_id] = start_date
                    else:
                        starts[stock_id] = self._earliest_date(
                            starts[stock_id], start_date
                        )
                holdings_by_star[star] = starts

            price_index = self._load_price_index(session, list(all_stock_ids))

        entries: list[CombinationEntry] = []
        for size in range(2, len(unique_superstars) + 1):
            for members in combinations(unique_superstars, size):
                common = set(holdings_by_star[members[0]])
                for star in members[1:]:
                    common &= set(holdings_by_star[star])

                common_pick_count = len(common)
                if (
                    min_common_picks is not None
                    and common_pick_count < min_common_picks
                ):
                    continue

                evaluable_count = 0
                success_count = 0
                for stock_id in common:
                    start_date = self._earliest_member_start(
                        members, holdings_by_star, stock_id
                    )
                    resolved = (
                        self._resolve_pick_prices(
                            price_index.get(stock_id, []), start_date, window_days
                        )
                        if start_date is not None
                        else None
                    )
                    if resolved is None:
                        continue
                    p_start, p_end = resolved
                    evaluable_count += 1
                    if self._is_success(self.pick_return(p_start, p_end), threshold):
                        success_count += 1

                if evaluable_count > 0:
                    success_rate: float | None = (
                        100.0 * success_count / evaluable_count
                    )
                else:
                    success_rate = None

                entries.append(
                    CombinationEntry(
                        superstars=list(members),
                        common_pick_count=common_pick_count,
                        evaluable_count=evaluable_count,
                        success_count=success_count,
                        success_rate=success_rate,
                    )
                )

        # Rank by success_rate descending; undefined rates (None) sort last.
        # Tie-break deterministically by common-pick count desc then member
        # names so the ordering is stable across runs.
        entries.sort(
            key=lambda e: (
                0 if e.success_rate is None else 1,
                e.success_rate if e.success_rate is not None else 0.0,
                e.common_pick_count,
                tuple(sorted(e.superstars)),
            ),
            reverse=True,
        )

        message: str | None = None
        if not entries:
            if len(unique_superstars) < 2:
                message = (
                    "At least two superstars are required to evaluate a "
                    "combination."
                )
            elif min_common_picks is not None:
                message = (
                    "No combinations met the minimum of "
                    f"{min_common_picks} common pick(s)."
                )
            else:
                message = "No combinations to evaluate."

        return CombinationResult(
            combinations=entries,
            min_common_picks=min_common_picks,
            positive_return_threshold=threshold,
            holding_window_days=window_days,
            message=message,
        )

    @staticmethod
    def _earliest_member_start(
        members: tuple[str, ...],
        holdings_by_star: dict[str, dict[str, date | None]],
        stock_id: str,
    ) -> date | None:
        """Earliest available ``P_start`` date for a common pick across members.

        Each member held ``stock_id`` under some reporting period(s); the
        earliest publication start date among them anchors the pick's return.
        Members whose start date is unavailable (missing/unparseable period) are
        ignored; returns ``None`` only when no member has an available start.
        """
        earliest: date | None = None
        for star in members:
            candidate = holdings_by_star[star].get(stock_id)
            earliest = AnalysisEngine._earliest_date(earliest, candidate)
        return earliest

    @staticmethod
    def _earliest_date(a: date | None, b: date | None) -> date | None:
        """Earlier of two optional dates, treating ``None`` as absent."""
        if a is None:
            return b
        if b is None:
            return a
        return a if a <= b else b

    def _load_price_index(
        self, session: Session, stock_ids: list[str]
    ) -> dict[str, list[tuple[date, float]]]:
        """Load PRICE_HISTORY for ``stock_ids`` as per-stock sorted price lists.

        Returns a mapping of ``stock_id`` to a list of ``(price_date,
        close_price)`` tuples sorted ascending by date, excluding rows whose
        close price is missing (a missing close cannot anchor a return).
        """
        index: dict[str, list[tuple[date, float]]] = {}
        if not stock_ids:
            return index
        rows = (
            session.query(
                PriceHistory.stock_id,
                PriceHistory.price_date,
                PriceHistory.close_price,
            )
            .filter(PriceHistory.stock_id.in_(set(stock_ids)))
            .all()
        )
        for stock_id, price_date, close_price in rows:
            if close_price is None:
                continue
            index.setdefault(stock_id, []).append((price_date, close_price))
        for points in index.values():
            points.sort(key=lambda point: point[0])
        return index

    @staticmethod
    def _resolve_pick_prices(
        prices: list[tuple[date, float]],
        start_date: date,
        holding_window_days: int,
    ) -> tuple[float, float] | None:
        """Resolve ``(P_start, P_end)`` for a pick, or ``None`` if unavailable.

        ``P_start`` is the earliest close on/after ``start_date``; ``P_end`` is
        the earliest close on/after ``P_start_date + holding_window_days``. A
        non-zero ``P_start`` is required so the return is well defined. Returns
        ``None`` when either price is missing or ``P_start`` is zero, marking
        the pick non-evaluable (Requirement 10.3).
        """
        start = AnalysisEngine._earliest_on_or_after(prices, start_date)
        if start is None:
            return None
        start_price_date, p_start = start
        if p_start == 0:
            return None
        end_target_date = start_price_date + timedelta(days=holding_window_days)
        end = AnalysisEngine._earliest_on_or_after(prices, end_target_date)
        if end is None:
            return None
        _, p_end = end
        return p_start, p_end

    @staticmethod
    def _earliest_on_or_after(
        prices: list[tuple[date, float]], target: date
    ) -> tuple[date, float] | None:
        """Earliest ``(date, close)`` whose date is on/after ``target``.

        ``prices`` must be sorted ascending by date. Returns ``None`` when no
        quote exists at or after ``target``.
        """
        for price_date, close_price in prices:
            if price_date >= target:
                return price_date, close_price
        return None

    @staticmethod
    def _period_publication_date(period_key: str | None) -> date | None:
        """Derive the date from which ``P_start`` is sought for a period.

        Parses the canonical reporting-period key, takes the period's end date,
        and adds :data:`PUBLICATION_LAG_DAYS` to approximate the source's
        publication date. Returns ``None`` for a missing or unparseable period
        key (such a pick cannot be evaluated and is excluded).
        """
        if not period_key:
            return None
        try:
            period = ReportingPeriod.parse(period_key)
        except ValueError:
            return None
        return AnalysisEngine._period_end_date(period) + timedelta(
            days=PUBLICATION_LAG_DAYS
        )

    @staticmethod
    def _period_end_date(period: ReportingPeriod) -> date:
        """The last calendar day of a quarterly or monthly reporting period."""
        if period.is_quarterly:
            assert period.quarter is not None
            end_month = period.quarter * 3
        else:
            assert period.month is not None
            end_month = period.month
        last_day = calendar.monthrange(period.year, end_month)[1]
        return date(period.year, end_month, last_day)

    @staticmethod
    def _industry_label(industry: str | None) -> str:
        """Normalize a stock's industry to a bucket label.

        Missing or blank/whitespace-only industries are grouped under
        ``"Unknown"``; otherwise the trimmed industry name is used.
        """
        if industry is None:
            return UNKNOWN_INDUSTRY
        trimmed = industry.strip()
        return trimmed if trimmed else UNKNOWN_INDUSTRY

    @staticmethod
    def _empty_message(period_key: str | None) -> str:
        """Explanatory message for an empty industry-focus result."""
        if period_key is not None:
            return (
                f"No holdings found for reporting period {period_key}; "
                "nothing to aggregate by industry."
            )
        return "No holdings found; nothing to aggregate by industry."
