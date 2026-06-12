"""Unit tests for the returns-analytics module.

All tests use a dict-backed FAKE price provider and hand-built HoldingSeries
objects. Nothing here touches yfinance or the network.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from tracker.analysis.returns import (
    INVESTABLE_LAG_DAYS,
    STATUS_ACTIVE,
    STATUS_EXITED,
    PositionReturn,
    compute_position_return,
    score_investor,
)
from tracker.scraper.superstar import HoldingSeries, QuarterHolding


# ---------------------------------------------------------------------------
# Test doubles / builders
# ---------------------------------------------------------------------------
class FakePriceProvider:
    """A dict-backed stub implementing the PriceProvider protocol.

    ``on_or_after`` maps ``(ticker_ns, date)`` -> price; lookups fall through to
    the *first* keyed date on/after the target so callers can register a single
    price for an investable date. ``current`` maps ``ticker_ns`` -> price.
    """

    def __init__(self, on_or_after=None, current=None):
        # {ticker_ns: {date: price}}
        self._on_or_after: dict[str, dict[date, float]] = on_or_after or {}
        self._current: dict[str, float] = current or {}
        self.calls: list[tuple[str, date]] = []  # records get_price_on_or_after

    def get_price_on_or_after(self, ticker_ns: str, target: date):
        self.calls.append((ticker_ns, target))
        per_ticker = self._on_or_after.get(ticker_ns, {})
        # Exact match first, then earliest registered date on/after target.
        if target in per_ticker:
            return per_ticker[target]
        candidates = sorted(d for d in per_ticker if d >= target)
        return per_ticker[candidates[0]] if candidates else None

    def get_current_price(self, ticker_ns: str):
        return self._current.get(ticker_ns)


def _q(key: str, year: int, month: int, day: int, pct):
    return QuarterHolding(
        quarter_key=key, quarter_end=date(year, month, day), holding_pct=pct
    )


def _series(ticker, series, *, name="Acme Ltd", exchange_hint="NS"):
    return HoldingSeries(
        stock_name=name,
        ticker=ticker,
        exchange_hint=exchange_hint,
        holding_value_cr=100.0,
        qty_held=1000.0,
        latest_change_pct=0.0,
        series=series,
    )


# Common quarter-end dates and their investable (+45d) dates.
Q1_END = date(2024, 3, 31)
Q1_INVESTABLE = Q1_END + timedelta(days=INVESTABLE_LAG_DAYS)  # 2024-05-15
Q4_END = date(2024, 12, 31)
Q4_INVESTABLE = Q4_END + timedelta(days=INVESTABLE_LAG_DAYS)  # 2025-02-14


# ---------------------------------------------------------------------------
# Single-position returns
# ---------------------------------------------------------------------------
def test_active_winner():
    """An active position whose current price exceeds entry is a positive return."""
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 6.0),  # newest, still held -> active
            _q("2024-09", 2024, 9, 30, 5.0),
            _q("2024-03", 2024, 3, 31, 4.0),  # entry quarter
        ],
    )
    provider = FakePriceProvider(
        on_or_after={"ACME.NS": {Q1_INVESTABLE: 100.0}},
        current={"ACME.NS": 150.0},
    )

    result = compute_position_return(holding, provider)

    assert result is not None
    assert result.status == STATUS_ACTIVE
    assert result.entry_quarter_key == "2024-03"
    assert result.entry_price == 100.0
    assert result.exit_price == 150.0
    assert result.total_return_pct == pytest.approx(50.0)


def test_active_loser():
    """An active position whose current price is below entry is a negative return."""
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 4.0),
            _q("2024-03", 2024, 3, 31, 5.0),
        ],
    )
    provider = FakePriceProvider(
        on_or_after={"ACME.NS": {Q1_INVESTABLE: 200.0}},
        current={"ACME.NS": 150.0},
    )

    result = compute_position_return(holding, provider)

    assert result is not None
    assert result.status == STATUS_ACTIVE
    assert result.total_return_pct == pytest.approx(-25.0)


def test_exited_position_uses_exit_quarter_price():
    """An exited position prices the exit at (exit quarter end + 45d)."""
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 0.0),  # newest: gone -> exited here
            _q("2024-09", 2024, 9, 30, 5.0),
            _q("2024-03", 2024, 3, 31, 4.0),  # entry quarter
        ],
    )
    provider = FakePriceProvider(
        on_or_after={
            "ACME.NS": {
                Q1_INVESTABLE: 100.0,
                Q4_INVESTABLE: 130.0,  # exit quarter (2024-12) + 45d
            }
        },
        # Current price deliberately different; must NOT be used for exited.
        current={"ACME.NS": 999.0},
    )

    result = compute_position_return(holding, provider)

    assert result is not None
    assert result.status == STATUS_EXITED
    assert result.entry_price == 100.0
    assert result.exit_price == 130.0  # not the current price
    assert result.total_return_pct == pytest.approx(30.0)


def test_missing_price_data_is_excluded():
    """No entry price available -> position is not evaluable (None)."""
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 6.0),
            _q("2024-03", 2024, 3, 31, 4.0),
        ],
    )
    provider = FakePriceProvider(on_or_after={}, current={"ACME.NS": 150.0})

    assert compute_position_return(holding, provider) is None


def test_no_ticker_is_not_evaluable():
    """A holding without a ticker cannot be evaluated."""
    holding = _series(
        None,
        [
            _q("2024-12", 2024, 12, 31, 6.0),
            _q("2024-03", 2024, 3, 31, 4.0),
        ],
    )
    provider = FakePriceProvider(current={"None.NS": 1.0})
    assert compute_position_return(holding, provider) is None


def test_no_entry_quarter_is_not_evaluable():
    """A series that was never positive has no entry quarter -> None."""
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 0.0),
            _q("2024-03", 2024, 3, 31, None),
        ],
    )
    provider = FakePriceProvider(current={"ACME.NS": 1.0})
    assert compute_position_return(holding, provider) is None


def test_investable_lag_is_applied():
    """Entry price is requested at quarter_end + 45 days, not quarter end."""
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 6.0),
            _q("2024-03", 2024, 3, 31, 4.0),  # entry quarter ends 2024-03-31
        ],
    )
    provider = FakePriceProvider(
        on_or_after={"ACME.NS": {Q1_INVESTABLE: 100.0}},
        current={"ACME.NS": 100.0},
    )

    result = compute_position_return(holding, provider)

    assert result is not None
    # The provider must have been asked for the +45d investable date.
    requested_dates = [d for (_t, d) in provider.calls]
    assert Q1_INVESTABLE in requested_dates
    assert Q1_END not in requested_dates  # never the raw quarter end
    assert result.entry_date == Q1_INVESTABLE


def test_cagr_annualization_for_multi_year_hold():
    """CAGR annualizes the total return over the holding period.

    Entry 2024-05-15 (Q1 +45d), exit 2025-02-14 (Q4 +45d): a ~275-day hold that
    doubled. CAGR = (2 ** (365.25/holding_days) - 1) * 100, and exceeds the
    100% total return because the period is under a year.
    """
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 0.0),  # exited at 2024-12
            _q("2024-09", 2024, 9, 30, 5.0),
            _q("2024-03", 2024, 3, 31, 4.0),
        ],
    )
    provider = FakePriceProvider(
        on_or_after={"ACME.NS": {Q1_INVESTABLE: 100.0, Q4_INVESTABLE: 200.0}},
    )

    result = compute_position_return(holding, provider)

    assert result is not None
    holding_days = (Q4_INVESTABLE - Q1_INVESTABLE).days
    assert result.holding_days == holding_days
    assert result.total_return_pct == pytest.approx(100.0)
    expected_cagr = (2.0 ** (365.25 / holding_days) - 1) * 100.0
    assert result.cagr_pct == pytest.approx(expected_cagr)
    # Sub-year double annualizes to more than 100%.
    assert result.cagr_pct > result.total_return_pct


def test_short_hold_cagr_equals_total_return():
    """When the hold is under 30 days, CAGR falls back to the total return."""
    # Entry and exit quarter ends only one quarter apart still gives >30d, so
    # build an entry whose investable date is < 30 days before the exit by using
    # the same quarter for entry and a near exit. Simplest: hold_days < 30.
    holding = _series(
        "ACME",
        [
            _q("2024-06", 2024, 6, 30, 0.0),  # exited
            _q("2024-03", 2024, 3, 31, 5.0),  # entry
        ],
    )
    # Q1 investable = 2024-05-15; Q2 (2024-06-30) investable = 2024-08-14.
    # That's > 30 days, so instead register a manual short window by pricing the
    # exit at the entry investable date's near neighbour. We exercise the branch
    # by choosing an exit quarter only ~10 days after entry investable date.
    entry_inv = date(2024, 3, 31) + timedelta(days=INVESTABLE_LAG_DAYS)
    # Override: make exit quarter end so that exit investable date is 20 days out.
    exit_q_end = entry_inv - timedelta(days=INVESTABLE_LAG_DAYS) + timedelta(days=20)
    holding.series[0] = QuarterHolding(
        quarter_key="2024-06", quarter_end=exit_q_end, holding_pct=0.0
    )
    exit_inv = exit_q_end + timedelta(days=INVESTABLE_LAG_DAYS)
    provider = FakePriceProvider(
        on_or_after={"ACME.NS": {entry_inv: 100.0, exit_inv: 110.0}},
    )

    result = compute_position_return(holding, provider)

    assert result is not None
    assert result.holding_days < 30
    assert result.cagr_pct == pytest.approx(result.total_return_pct)
    assert result.cagr_pct == pytest.approx(10.0)


def test_exited_falls_back_to_current_price_when_exit_price_missing():
    """Exited but exit-quarter price unavailable -> use current price."""
    holding = _series(
        "ACME",
        [
            _q("2024-12", 2024, 12, 31, 0.0),
            _q("2024-03", 2024, 3, 31, 4.0),
        ],
    )
    provider = FakePriceProvider(
        on_or_after={"ACME.NS": {Q1_INVESTABLE: 100.0}},  # no exit price
        current={"ACME.NS": 120.0},
    )

    result = compute_position_return(holding, provider)

    assert result is not None
    assert result.status == STATUS_EXITED
    assert result.exit_price == 120.0
    assert result.total_return_pct == pytest.approx(20.0)


# ---------------------------------------------------------------------------
# Scorecard aggregation
# ---------------------------------------------------------------------------
def test_scorecard_aggregation():
    """Win rate, averages, and best/worst aggregate over evaluable positions."""
    winner = _series(
        "WIN",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Winner",
    )
    loser = _series(
        "LOSE",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Loser",
    )
    flat = _series(
        "FLAT",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Flat",
    )
    # No price data -> excluded.
    excluded = _series(
        "GONE",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Excluded",
    )

    provider = FakePriceProvider(
        on_or_after={
            "WIN.NS": {Q1_INVESTABLE: 100.0},
            "LOSE.NS": {Q1_INVESTABLE: 100.0},
            "FLAT.NS": {Q1_INVESTABLE: 100.0},
            # GONE.NS intentionally absent.
        },
        current={
            "WIN.NS": 150.0,   # +50%
            "LOSE.NS": 50.0,   # -50%
            "FLAT.NS": 110.0,  # +10%
            "GONE.NS": 200.0,
        },
    )

    card = score_investor(
        "Big Bull", "individual", [winner, loser, flat, excluded], provider
    )

    assert card.total_positions == 4
    assert card.evaluable_positions == 3
    assert card.excluded_positions == 1
    assert card.win_count == 2  # WIN and FLAT
    assert card.win_rate_pct == pytest.approx(2 / 3 * 100.0)
    # returns: +50, -50, +10 -> avg 10/3, median 10
    assert card.avg_return_pct == pytest.approx((50.0 - 50.0 + 10.0) / 3)
    assert card.median_return_pct == pytest.approx(10.0)
    assert isinstance(card.best_position, PositionReturn)
    assert card.best_position.stock_name == "Winner"
    assert card.worst_position.stock_name == "Loser"


def test_scorecard_all_excluded():
    """With no evaluable positions the rate/averages are None."""
    holding = _series(
        "GONE",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
    )
    provider = FakePriceProvider(on_or_after={}, current={})

    card = score_investor("Nobody", "fii", [holding], provider)

    assert card.total_positions == 1
    assert card.evaluable_positions == 0
    assert card.excluded_positions == 1
    assert card.win_rate_pct is None
    assert card.avg_return_pct is None
    assert card.median_return_pct is None
    assert card.avg_cagr_pct is None
    assert card.best_position is None
    assert card.worst_position is None
