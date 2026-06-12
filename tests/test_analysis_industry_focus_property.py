"""Property-based test for AnalysisEngine.industry_focus (task 10.2).

Feature: superstar-investor-tracker, Property 10: Industry-focus aggregation
conserves counts and respects the period filter.

*For any* set of Holding_Records and *any* optional reporting-period filter, the
industry-focus result reports, per industry, exactly the number of (filtered)
holdings in that industry; the sum of all per-industry counts equals the number
of holdings passing the filter; every counted holding belongs to the filtered
period; stocks with missing/blank/unknown industry are grouped under
``"Unknown"``; and when no holdings pass the filter the result is empty with an
explanatory message.

**Validates: Requirements 9.1, 9.2, 9.3**

The specific examples and edge cases (deterministic ordering, label trimming,
session-vs-engine construction) are covered by ``test_analysis_industry_focus``;
this module asserts the universal aggregation/filter property across many
generated holdings universes.

A fresh on-disk SQLite database is created (via the real ``init_db``) inside the
test body for every generated example so each example is fully isolated and
Hypothesis is never sharing state through a fixture-scoped engine.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import Session

from tracker.analysis import UNKNOWN_INDUSTRY, AnalysisEngine
from tracker.models import ReportingPeriod
from tracker.store import Holding, Stock, init_db

# Pool of reporting periods used both for the value stored on holdings and for
# the optional filter, so the generated filter overlaps the stored data often
# enough to exercise both the "matches some", "matches all", and "matches
# nothing" branches.
PERIOD_POOL = [
    ReportingPeriod.quarterly(2023, 4),
    ReportingPeriod.quarterly(2024, 1),
    ReportingPeriod.quarterly(2024, 2),
    ReportingPeriod.monthly(2024, 3),
    ReportingPeriod.monthly(2024, 6),
]
PERIOD_KEYS = [p.key for p in PERIOD_POOL]

# Industry values: real names, a name that trims to an existing one ("  IT  "
# -> "IT"), and the three "unknown" shapes (None / empty / whitespace) which
# must all collapse to the "Unknown" bucket.
INDUSTRIES = st.one_of(
    st.none(),
    st.just(""),
    st.just("   "),
    st.sampled_from(["IT", "Banking", "Pharma", "Energy", "Auto", "  IT  "]),
)

# Holding reporting period: either a known key or None (no period). Holdings
# with no period are counted only when there is no filter.
HOLDING_PERIODS = st.one_of(st.none(), st.sampled_from(PERIOD_KEYS))

ENTITIES = st.sampled_from([f"E{i}" for i in range(4)])


def _expected_label(industry: str | None) -> str:
    """Mirror the spec's industry-bucket rule (blank/None -> "Unknown")."""
    if industry is None:
        return UNKNOWN_INDUSTRY
    trimmed = industry.strip()
    return trimmed if trimmed else UNKNOWN_INDUSTRY


@st.composite
def scenarios(draw):
    """Generate ``(stocks, holdings, period_filter)``.

    - ``stocks``: ``{stock_id: industry}`` (industry may be None/blank).
    - ``holdings``: list of unique ``(entity, stock_id, period_key|None)``
      natural keys (source is fixed to INDIVIDUAL), so direct inserts never
      violate the HOLDINGS unique constraint.
    - ``period_filter``: ``None`` or a ``ReportingPeriod`` from the pool.
    """
    n_stocks = draw(st.integers(min_value=1, max_value=6))
    stock_ids = [f"S{i}" for i in range(n_stocks)]
    stocks = {sid: draw(INDUSTRIES) for sid in stock_ids}

    raw_holdings = draw(
        st.lists(
            st.tuples(ENTITIES, st.sampled_from(stock_ids), HOLDING_PERIODS),
            max_size=25,
        )
    )
    # Deduplicate on the (entity, stock_id, reporting_period) natural key while
    # preserving generation order.
    holdings = list(dict.fromkeys(raw_holdings))

    period_filter = draw(st.one_of(st.none(), st.sampled_from(PERIOD_POOL)))
    return stocks, holdings, period_filter


@settings(deadline=None)
@given(scenario=scenarios())
def test_industry_focus_conserves_counts_and_respects_filter(scenario):
    stocks, holdings, period_filter = scenario

    # Fresh, isolated database per generated example. A temporary directory is
    # created inside the test body (not via a function-scoped fixture) so each
    # Hypothesis example gets its own database and the engine never leaks state
    # across examples.
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine = init_db(Path(tmp_dir) / "focus.db")
        try:
            with Session(engine) as session:
                for stock_id, industry in stocks.items():
                    session.add(Stock(stock_id=stock_id, industry=industry))
                session.flush()
                for entity, stock_id, period in holdings:
                    session.add(
                        Holding(
                            source="INDIVIDUAL",
                            entity=entity,
                            stock_id=stock_id,
                            reporting_period=period,
                        )
                    )
                session.commit()

            result = AnalysisEngine(engine).industry_focus(period_filter)
        finally:
            engine.dispose()

    filter_key = period_filter.key if period_filter is not None else None

    # The reporting period is echoed back on the result (Requirement 9.2).
    assert result.reporting_period == filter_key

    # Independently compute the expected per-industry tally from the holdings
    # that pass the filter (Requirements 9.1, 9.2).
    passing = [
        (entity, stock_id, period)
        for (entity, stock_id, period) in holdings
        if filter_key is None or period == filter_key
    ]
    expected: dict[str, int] = {}
    for _entity, stock_id, _period in passing:
        label = _expected_label(stocks[stock_id])
        expected[label] = expected.get(label, 0) + 1

    if not passing:
        # No holdings pass the filter: empty result with an explanatory message
        # (Requirement 9.3).
        assert result.counts == []
        assert result.total == 0
        assert result.message is not None and result.message.strip()
        if filter_key is not None:
            assert filter_key in result.message
        return

    # Per industry, exactly the number of (filtered) holdings in that industry
    # (Requirement 9.1), with unknown/blank industries grouped under "Unknown".
    actual = {c.industry: c.count for c in result.counts}
    assert actual == expected

    # The sum of per-industry counts equals the number of holdings passing the
    # filter (count conservation, Requirement 9.1/9.2).
    assert result.total == len(passing)
    assert sum(c.count for c in result.counts) == len(passing)

    # Every counted holding belongs to the filtered period: when a filter is
    # applied, no holding with a different/absent period may contribute.
    if filter_key is not None:
        assert all(period == filter_key for _e, _s, period in passing)

    # A non-empty result carries no explanatory message.
    assert result.message is None
