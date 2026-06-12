"""Property-based test for AnalysisEngine.combination_success_rate (task 10.6).

Feature: superstar-investor-tracker, Property 12: Combination analysis uses set
intersection, filters by minimum, and ranks descending.

*For any* set of Superstar portfolios and *any* minimum-common-picks value, the
common picks of each evaluated combination equal the set intersection of its
members' held stocks, every returned combination has a common-pick count at
least the configured minimum, and the returned combinations are ordered by
success rate in non-increasing order (combinations with an undefined rate
sorting last).

**Validates: Requirements 11.1, 11.2, 11.3**

The specific examples and edge cases (earliest-P_start anchoring, the
no-evaluable-common-pick message, the fewer-than-two-superstars message) are
covered by the example tests; this module asserts the universal
intersection / minimum-filter / descending-order property across many generated
portfolio universes.

A fresh on-disk SQLite database is created (via the real ``init_db``) inside the
test body for every generated example so each example is fully isolated and
Hypothesis never shares state through a fixture-scoped engine. Every superstar
holds each of its stocks under a single reporting period, so the HOLDINGS
natural key ``(source, entity, stock_id, reporting_period)`` is never violated,
and each distinct stock_id is inserted once into STOCKS.

The expected common picks of a combination are computed here *independently* as
the set intersection of the members' held stock_id sets, so the engine's result
is checked against a definition derived without reusing the engine's internals.
"""

from __future__ import annotations

import calendar
import tempfile
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import Session

from tracker.analysis import PUBLICATION_LAG_DAYS, AnalysisEngine
from tracker.config import AnalysisConfig
from tracker.models import ReportingPeriod
from tracker.store import Holding, PriceHistory, Stock, init_db

# A single reporting period anchors every holding; its exact value does not
# affect the intersection / ordering property, only the price-lookup dates.
PERIOD = ReportingPeriod.quarterly(2024, 1)
PERIOD_KEY = PERIOD.key

# A small, fixed pool keeps combinations and intersections tractable while
# still producing rich overlap structure across generated portfolios.
SUPERSTAR_POOL = ["Investor A", "Investor B", "Investor C", "Investor D"]
STOCK_POOL = [f"T{i}" for i in range(6)]

WINDOW_DAYS = st.sampled_from([30, 90, 180, 365])
THRESHOLDS = st.sampled_from([-0.5, 0.0, 0.05, 0.10, 0.25])

P_START = st.floats(
    min_value=1.0, max_value=1000.0, allow_nan=False, allow_infinity=False
)
P_END = st.floats(
    min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False
)


def _period_end_date(period_key: str) -> date:
    """Last calendar day of the reporting period, mirroring the engine."""
    period = ReportingPeriod.parse(period_key)
    if period.is_quarterly:
        assert period.quarter is not None
        end_month = period.quarter * 3
    else:
        assert period.month is not None
        end_month = period.month
    last_day = calendar.monthrange(period.year, end_month)[1]
    return date(period.year, end_month, last_day)


def _publication_date(period_key: str) -> date:
    """Derived ``P_start`` search date: period end + publication lag."""
    return _period_end_date(period_key) + timedelta(days=PUBLICATION_LAG_DAYS)


@st.composite
def portfolios(draw):
    """Generate a universe of superstar portfolios plus per-stock price data.

    Returns a dict with:
    - ``superstars``: an ordered list of >= 2 distinct superstar names.
    - ``holdings``: ``{superstar -> set(stock_id)}`` -- the stocks each holds.
    - ``stock_meta``: ``{stock_id -> {has_prices, p_start, p_end}}`` for every
      stock in the pool. Stocks with ``has_prices`` get a start quote at the
      publication date and an end quote at the window boundary (so the pick is
      evaluable); the rest get no price history (non-evaluable), which lets
      combinations land on either a defined or an undefined success rate.
    """
    count = draw(st.integers(min_value=2, max_value=len(SUPERSTAR_POOL)))
    superstars = SUPERSTAR_POOL[:count]

    holdings = {
        star: set(
            draw(
                st.lists(
                    st.sampled_from(STOCK_POOL),
                    unique=True,
                    max_size=len(STOCK_POOL),
                )
            )
        )
        for star in superstars
    }

    stock_meta = {
        stock_id: {
            "has_prices": draw(st.booleans()),
            "p_start": draw(P_START),
            "p_end": draw(P_END),
        }
        for stock_id in STOCK_POOL
    }

    return {
        "superstars": superstars,
        "holdings": holdings,
        "stock_meta": stock_meta,
    }


@settings(deadline=None)
@given(
    universe=portfolios(),
    window_days=WINDOW_DAYS,
    threshold=THRESHOLDS,
    min_choice=st.one_of(
        st.none(), st.integers(min_value=0, max_value=len(STOCK_POOL) + 1)
    ),
)
def test_combination_analysis_intersection_filter_and_order(
    universe, window_days, threshold, min_choice
):
    superstars = universe["superstars"]
    holdings = universe["holdings"]
    stock_meta = universe["stock_meta"]

    cfg = AnalysisConfig(
        holding_window_days=window_days, positive_return_threshold=threshold
    )

    # Independently compute the expected common picks per combination via set
    # intersection (Requirement 11.1), then apply the minimum-common-picks
    # filter (Requirement 11.3). Keyed by the sorted member tuple so it can be
    # matched against the engine's entries regardless of member ordering.
    expected_common: dict[tuple[str, ...], set[str]] = {}
    for size in range(2, len(superstars) + 1):
        for members in combinations(superstars, size):
            common = set(holdings[members[0]])
            for star in members[1:]:
                common &= holdings[star]
            expected_common[tuple(sorted(members))] = common

    expected_after_filter = {
        key: common
        for key, common in expected_common.items()
        if min_choice is None or len(common) >= min_choice
    }

    # Fresh, isolated database per generated example.
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine = init_db(Path(tmp_dir) / "combination.db")
        try:
            pub_date = _publication_date(PERIOD_KEY)
            end_date = pub_date + timedelta(days=window_days)
            with Session(engine) as session:
                # Each distinct stock_id is inserted once into STOCKS, with
                # optional price history that determines evaluability.
                for stock_id in STOCK_POOL:
                    session.add(Stock(stock_id=stock_id, industry="IT"))
                    session.flush()
                    meta = stock_meta[stock_id]
                    if meta["has_prices"]:
                        session.add(
                            PriceHistory(
                                stock_id=stock_id,
                                price_date=pub_date,
                                close_price=meta["p_start"],
                            )
                        )
                        session.add(
                            PriceHistory(
                                stock_id=stock_id,
                                price_date=end_date,
                                close_price=meta["p_end"],
                            )
                        )

                # Each superstar holds its stocks under the single period, so
                # the HOLDINGS natural key is unique for every row.
                for star in superstars:
                    for stock_id in holdings[star]:
                        session.add(
                            Holding(
                                source="INDIVIDUAL",
                                entity=star,
                                stock_id=stock_id,
                                reporting_period=PERIOD_KEY,
                            )
                        )
                session.commit()

            result = AnalysisEngine(engine).combination_success_rate(
                superstars, cfg, min_common_picks=min_choice
            )
        finally:
            engine.dispose()

    entries = result.combinations

    # The returned combinations are exactly the size>=2 combinations surviving
    # the minimum-common-picks filter; member sets are unique per combination.
    returned_keys = [tuple(sorted(e.superstars)) for e in entries]
    assert len(returned_keys) == len(set(returned_keys))
    assert set(returned_keys) == set(expected_after_filter)

    by_key = {tuple(sorted(e.superstars)): e for e in entries}
    for key, entry in by_key.items():
        # Requirement 11.1: common picks equal the set intersection of members'
        # held stocks (checked via the count the engine reports).
        assert entry.common_pick_count == len(expected_common[key])

        # Requirement 11.3: every returned combination meets the minimum.
        if min_choice is not None:
            assert entry.common_pick_count >= min_choice

    # Requirement 11.2: combinations are ordered by success_rate in
    # non-increasing order, with undefined (None) rates sorting last.
    for earlier, later in zip(entries, entries[1:]):
        if earlier.success_rate is None:
            # Once an undefined rate appears, all following must also be None.
            assert later.success_rate is None
        elif later.success_rate is not None:
            assert earlier.success_rate >= later.success_rate

    # Every defined rate lies in [0, 100].
    for entry in entries:
        if entry.success_rate is not None:
            assert 0.0 <= entry.success_rate <= 100.0

    # The filter and configured parameters are reported for transparency.
    assert result.min_common_picks == min_choice
    assert result.positive_return_threshold == threshold
    assert result.holding_window_days == window_days
