"""Property-based test for AnalysisEngine.investor_success_rate (task 10.4).

Feature: superstar-investor-tracker, Property 11: Success-rate computation
matches its definition.

*For any* set of a Superstar's picks with synthetic price data, the success rate
equals ``100 * (count of evaluable picks meeting the threshold) / (count of
evaluable picks)``; picks lacking the required price data are excluded and
reported in ``excluded_count``; the rate lies in ``[0, 100]`` whenever there is
at least one evaluable pick; and the result reports the threshold and holding
window used.

**Validates: Requirements 10.1, 10.2, 10.3, 10.4**

The specific examples and edge cases (the pick-return formula, roll-forward to
the next available quote, per-superstar isolation, missing reporting period) are
covered by ``test_analysis_success_rate``; this module asserts the universal
counting/rate property across many generated pick universes.

A fresh on-disk SQLite database is created (via the real ``init_db``) inside the
test body for every generated example so each example is fully isolated and
Hypothesis never shares state through a fixture-scoped engine. Each pick is
given a unique stock_id so seeding never violates the HOLDINGS natural-key
constraint or the STOCKS primary key.

The test mirrors the engine's start-date convention independently: for a
reporting period it derives ``P_start`` search date as ``period_end_date +
PUBLICATION_LAG_DAYS`` (11 days), seeds a quote exactly on that date and another
exactly at ``start_date + holding_window_days``, so the expected evaluable and
success counts can be computed without reusing the engine's internals.
"""

from __future__ import annotations

import calendar
import tempfile
from datetime import date, timedelta
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import Session

from tracker.analysis import PUBLICATION_LAG_DAYS, AnalysisEngine
from tracker.config import AnalysisConfig
from tracker.models import ReportingPeriod
from tracker.store import Holding, PriceHistory, Stock, init_db

SUPERSTAR = "Investor A"

# Pool of reporting periods (quarterly and monthly) so the publication-date
# derivation is exercised across period shapes.
PERIOD_POOL = [
    ReportingPeriod.quarterly(2023, 4),
    ReportingPeriod.quarterly(2024, 1),
    ReportingPeriod.quarterly(2024, 2),
    ReportingPeriod.monthly(2024, 3),
    ReportingPeriod.monthly(2024, 6),
]
PERIOD_KEYS = [p.key for p in PERIOD_POOL]

# Holding windows the analytics measure returns over.
WINDOW_DAYS = st.sampled_from([30, 90, 180, 365])

# Positive-return thresholds expressed as fractions (negative, zero, positive).
THRESHOLDS = st.sampled_from([-0.5, -0.1, 0.0, 0.05, 0.10, 0.25, 1.0])

# Synthetic prices. ``p_start`` is strictly positive so an evaluable pick has a
# well-defined return; ``p_end`` may be anything non-negative.
P_START = st.floats(min_value=1.0, max_value=1000.0, allow_nan=False, allow_infinity=False)
P_END = st.floats(min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False)

# How a pick's price data is shaped, which determines whether it is evaluable:
# - "evaluable":  quotes at both the start date and the window-end date.
# - "no_prices":  no price history at all -> excluded.
# - "start_only": only a start quote, no window-end quote -> excluded.
# - "zero_start": a zero start price (and a valid end) -> excluded (undefined
#                 return denominator, Requirement 10.3).
KIND = st.sampled_from(["evaluable", "no_prices", "start_only", "zero_start"])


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
def picks(draw):
    """Generate a list of picks, each fully describing its synthetic prices.

    Each pick is a dict with the reporting period, the price-data ``kind``, and
    the start/end prices to seed. A unique ``stock_id`` is assigned per pick so
    the HOLDINGS natural key and the STOCKS primary key never collide.
    """
    raw = draw(
        st.lists(
            st.tuples(st.sampled_from(PERIOD_KEYS), KIND, P_START, P_END),
            max_size=15,
        )
    )
    return [
        {
            "stock_id": f"S{i}",
            "period_key": period_key,
            "kind": kind,
            "p_start": p_start,
            "p_end": p_end,
        }
        for i, (period_key, kind, p_start, p_end) in enumerate(raw)
    ]


@settings(deadline=None)
@given(picks=picks(), window_days=WINDOW_DAYS, threshold=THRESHOLDS)
def test_success_rate_matches_definition(picks, window_days, threshold):
    cfg = AnalysisConfig(
        holding_window_days=window_days, positive_return_threshold=threshold
    )

    # Independently compute the expected evaluable/success/excluded counts from
    # the generated picks, mirroring the engine's evaluability rule.
    expected_evaluable = 0
    expected_success = 0
    expected_excluded = 0
    for pick in picks:
        if pick["kind"] == "evaluable":
            expected_evaluable += 1
            ret = (pick["p_end"] - pick["p_start"]) / pick["p_start"]
            if ret >= threshold:
                expected_success += 1
        else:
            # no_prices / start_only / zero_start are all non-evaluable.
            expected_excluded += 1

    # Fresh, isolated database per generated example.
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine = init_db(Path(tmp_dir) / "success.db")
        try:
            with Session(engine) as session:
                for pick in picks:
                    stock_id = pick["stock_id"]
                    period_key = pick["period_key"]
                    session.add(Stock(stock_id=stock_id, industry="IT"))
                    session.flush()
                    session.add(
                        Holding(
                            source="INDIVIDUAL",
                            entity=SUPERSTAR,
                            stock_id=stock_id,
                            reporting_period=period_key,
                        )
                    )

                    pub_date = _publication_date(period_key)
                    end_date = pub_date + timedelta(days=window_days)
                    kind = pick["kind"]
                    if kind == "evaluable":
                        session.add(
                            PriceHistory(
                                stock_id=stock_id,
                                price_date=pub_date,
                                close_price=pick["p_start"],
                            )
                        )
                        session.add(
                            PriceHistory(
                                stock_id=stock_id,
                                price_date=end_date,
                                close_price=pick["p_end"],
                            )
                        )
                    elif kind == "start_only":
                        session.add(
                            PriceHistory(
                                stock_id=stock_id,
                                price_date=pub_date,
                                close_price=pick["p_start"],
                            )
                        )
                    elif kind == "zero_start":
                        session.add(
                            PriceHistory(
                                stock_id=stock_id,
                                price_date=pub_date,
                                close_price=0.0,
                            )
                        )
                        session.add(
                            PriceHistory(
                                stock_id=stock_id,
                                price_date=end_date,
                                close_price=pick["p_end"],
                            )
                        )
                    # "no_prices": seed nothing.
                session.commit()

            result = AnalysisEngine(engine).investor_success_rate(SUPERSTAR, cfg)
        finally:
            engine.dispose()

    # Counts match the independent computation (Requirements 10.2, 10.3).
    assert result.evaluable_count == expected_evaluable
    assert result.success_count == expected_success
    assert result.excluded_count == expected_excluded

    # Every pick is accounted for as either evaluable or excluded.
    assert result.evaluable_count + result.excluded_count == len(picks)

    # The rate is exactly the definition (Requirement 10.1) and lies in [0, 100]
    # whenever there is at least one evaluable pick.
    if expected_evaluable > 0:
        assert result.success_rate is not None
        assert result.success_rate == 100.0 * expected_success / expected_evaluable
        assert 0.0 <= result.success_rate <= 100.0
        assert result.message is None
    else:
        assert result.success_rate is None
        assert result.message is not None and result.message.strip()

    # The configured threshold and holding window are reported (Requirement 10.4).
    assert result.positive_return_threshold == threshold
    assert result.holding_window_days == window_days
