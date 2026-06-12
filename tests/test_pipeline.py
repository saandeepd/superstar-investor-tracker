"""Unit tests for the explicit staged pipeline.

Every test uses a dict-backed FAKE price provider and hand-built HoldingSeries
objects. Nothing here touches yfinance or the network.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from tracker.analysis.returns import INVESTABLE_LAG_DAYS, STATUS_ACTIVE
from tracker.pipeline.stages import (
    CleanHolding,
    EnrichedPosition,
    TimeseriesRow,
    canonical_stock_key,
    enrich_positions,
    filter_holdings,
    reduce_fields,
    run_pipeline,
    to_timeseries_rows,
)
from tracker.scraper.superstar import HoldingSeries, QuarterHolding


# ---------------------------------------------------------------------------
# Test doubles / builders (mirrors tests/test_returns.py)
# ---------------------------------------------------------------------------
class FakePriceProvider:
    """A dict-backed stub implementing the PriceProvider protocol."""

    def __init__(self, on_or_after=None, current=None):
        self._on_or_after: dict[str, dict[date, float]] = on_or_after or {}
        self._current: dict[str, float] = current or {}

    def get_price_on_or_after(self, ticker_ns: str, target: date):
        per_ticker = self._on_or_after.get(ticker_ns, {})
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


def _series(
    ticker,
    series,
    *,
    name="Acme Ltd",
    exchange_hint="NS",
    value=100.0,
    qty=1000.0,
    change=0.0,
):
    return HoldingSeries(
        stock_name=name,
        ticker=ticker,
        exchange_hint=exchange_hint,
        holding_value_cr=value,
        qty_held=qty,
        latest_change_pct=change,
        series=series,
    )


# Common quarter-end + investable (+45d) dates.
Q1_END = date(2024, 3, 31)
Q1_INVESTABLE = Q1_END + timedelta(days=INVESTABLE_LAG_DAYS)  # 2024-05-15


# ===========================================================================
# 1. FILTER
# ===========================================================================
def test_filter_drops_blank_total_and_no_series_rows():
    good = _series(
        "ACME",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Acme Ltd",
    )
    blank = _series("X", [_q("2024-12", 2024, 12, 31, 1.0)], name="   ")
    total = _series("Y", [_q("2024-12", 2024, 12, 31, 1.0)], name="Total")
    grand = _series("Z", [_q("2024-12", 2024, 12, 31, 1.0)], name="grand total")
    no_series = _series("W", [], name="Empty Co")

    kept, stats = filter_holdings([good, blank, total, grand, no_series])

    assert [h.stock_name for h in kept] == ["Acme Ltd"]
    assert stats.input_count == 5
    assert stats.kept_count == 1
    assert stats.dropped_count == 4
    assert stats.drop_reasons == {
        "blank_name": 1,
        "junk_row": 2,  # "Total" + "grand total" (case-insensitive)
        "no_series": 1,
    }


def test_filter_keeps_all_when_clean():
    a = _series("A", [_q("2024-12", 2024, 12, 31, 1.0)], name="Alpha")
    b = _series("B", [_q("2024-12", 2024, 12, 31, 2.0)], name="Beta")

    kept, stats = filter_holdings([a, b])

    assert stats.input_count == stats.kept_count == 2
    assert stats.dropped_count == 0
    assert stats.drop_reasons == {}


# ===========================================================================
# 2. REDUCE
# ===========================================================================
def test_reduce_computes_yahoo_symbol_and_keeps_useful_fields():
    holding = _series(
        "METROBRAND",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Metro Brands Ltd",
        exchange_hint="NS",
        value=250.0,
        qty=5000.0,
        change=1.5,
    )

    clean = reduce_fields(holding)

    assert isinstance(clean, CleanHolding)
    assert clean.stock_name == "Metro Brands Ltd"
    assert clean.ticker == "METROBRAND"
    assert clean.yahoo_symbol == "METROBRAND.NS"
    assert clean.holding_value_cr == 250.0
    assert clean.qty_held == 5000.0
    assert clean.latest_change_pct == 1.5
    assert clean.latest_holding_pct == 6.0
    assert clean.is_active is True
    assert clean.entry_quarter_key == "2024-03"
    # series reduced to (quarter_key, holding_pct) pairs only.
    assert clean.series == [("2024-12", 6.0), ("2024-03", 4.0)]


def test_reduce_yahoo_symbol_defaults_exchange_and_handles_missing_ticker():
    with_hint = reduce_fields(
        _series("TCS", [_q("2024-12", 2024, 12, 31, 1.0)], exchange_hint=None)
    )
    assert with_hint.yahoo_symbol == "TCS.NS"  # default exchange

    no_ticker = reduce_fields(
        _series(None, [_q("2024-12", 2024, 12, 31, 1.0)])
    )
    assert no_ticker.yahoo_symbol is None


# ===========================================================================
# 3. TRANSFORM / NORMALIZE to long format
# ===========================================================================
def test_to_timeseries_rows_explodes_wide_to_long_and_skips_none():
    clean = reduce_fields(
        _series(
            "ACME",
            [
                _q("2024-12", 2024, 12, 31, 6.0),
                _q("2024-09", 2024, 9, 30, None),  # skipped
                _q("2024-03", 2024, 3, 31, 4.0),
            ],
            name="Acme Ltd",
            value=100.0,
            qty=1000.0,
        )
    )

    rows = to_timeseries_rows("Big Bull", "individual", clean)

    assert all(isinstance(r, TimeseriesRow) for r in rows)
    assert [r.quarter_key for r in rows] == ["2024-12", "2024-03"]  # None dropped
    assert [r.holding_pct for r in rows] == [6.0, 4.0]
    first = rows[0]
    assert first.investor == "Big Bull"
    assert first.category == "individual"
    assert first.stock_name == "Acme Ltd"
    assert first.ticker == "ACME"
    assert first.qty == 1000.0
    assert first.value_cr == 100.0


def test_to_timeseries_rows_all_none_yields_nothing():
    clean = reduce_fields(
        _series("ACME", [_q("2024-12", 2024, 12, 31, None)])
    )
    assert to_timeseries_rows("Inv", "cat", clean) == []


# ===========================================================================
# 4. ENRICH
# ===========================================================================
def test_enrich_produces_priced_and_unpriced_with_conviction():
    priced = _series(
        "WIN",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Winner Ltd",
    )
    unpriced = _series(
        "GONE",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Unpriced Ltd",
    )
    provider = FakePriceProvider(
        on_or_after={"WIN.NS": {Q1_INVESTABLE: 100.0}},  # GONE absent
        current={"WIN.NS": 150.0},
    )
    conviction = {"Winner Ltd": 3}  # 3 investors hold it; Unpriced defaults to 1

    positions = enrich_positions(
        "Big Bull", "individual", [priced, unpriced], provider, conviction
    )

    assert len(positions) == 2
    by_name = {p.stock_name: p for p in positions}

    win = by_name["Winner Ltd"]
    assert isinstance(win, EnrichedPosition)
    assert win.evaluable is True
    assert win.status == STATUS_ACTIVE
    assert win.yahoo_symbol == "WIN.NS"
    assert win.entry_price == 100.0
    assert win.exit_price == 150.0
    assert win.total_return_pct == pytest.approx(50.0)
    assert win.conviction_count == 3
    assert win.holding_value_cr == 100.0

    gone = by_name["Unpriced Ltd"]
    assert gone.evaluable is False
    assert gone.status is None
    assert gone.entry_price is None
    assert gone.exit_price is None
    assert gone.total_return_pct is None
    assert gone.cagr_pct is None
    assert gone.holding_days is None
    assert gone.conviction_count == 1  # default
    # Even unpriced, descriptive fields survive.
    assert gone.yahoo_symbol == "GONE.NS"
    assert gone.entry_quarter_key == "2024-03"
    assert gone.latest_holding_pct == 6.0


def test_enrich_default_conviction_is_one():
    holding = _series(
        "ACME",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
    )
    provider = FakePriceProvider(
        on_or_after={"ACME.NS": {Q1_INVESTABLE: 100.0}},
        current={"ACME.NS": 100.0},
    )

    positions = enrich_positions("Inv", "cat", [holding], provider)

    assert positions[0].conviction_count == 1


# ===========================================================================
# 5. NORMALIZE helper
# ===========================================================================
def test_canonical_stock_key_normalizes():
    assert canonical_stock_key("  Metro  Brands   Ltd ") == "metro brands ltd"
    assert canonical_stock_key("ACME") == "acme"
    assert canonical_stock_key("a\tb\nc") == "a b c"
    assert canonical_stock_key("") == ""
    # Cosmetically different spellings collapse to the same key.
    assert canonical_stock_key("Tata  Motors") == canonical_stock_key("tata motors")


# ===========================================================================
# Orchestration end-to-end
# ===========================================================================
def test_run_pipeline_end_to_end_counts_and_stage_log():
    winner = _series(
        "WIN",
        [
            _q("2024-12", 2024, 12, 31, 6.0),
            _q("2024-09", 2024, 9, 30, 5.0),
            _q("2024-03", 2024, 3, 31, 4.0),
        ],
        name="Winner Ltd",
    )
    unpriced = _series(
        "GONE",
        [_q("2024-12", 2024, 12, 31, 6.0), _q("2024-03", 2024, 3, 31, 4.0)],
        name="Unpriced Ltd",
    )
    total_row = _series("T", [_q("2024-12", 2024, 12, 31, 1.0)], name="Total")
    blank_row = _series("B", [_q("2024-12", 2024, 12, 31, 1.0)], name="  ")
    no_series = _series("N", [], name="Empty Co")

    holdings = [winner, unpriced, total_row, blank_row, no_series]

    provider = FakePriceProvider(
        on_or_after={"WIN.NS": {Q1_INVESTABLE: 100.0}},
        current={"WIN.NS": 150.0},
    )
    conviction = {"Winner Ltd": 2}

    result = run_pipeline(
        "Big Bull", "individual", holdings, provider, conviction
    )

    # FILTER: 5 in, 2 kept (winner + unpriced), 3 dropped.
    assert result.filter_stats.input_count == 5
    assert result.filter_stats.kept_count == 2
    assert result.filter_stats.dropped_count == 3
    assert result.filter_stats.drop_reasons == {
        "junk_row": 1,
        "blank_name": 1,
        "no_series": 1,
    }

    # TRANSFORM: winner has 3 quarters, unpriced has 2 -> 5 long rows.
    assert len(result.timeseries_rows) == 5
    assert {r.stock_name for r in result.timeseries_rows} == {
        "Winner Ltd",
        "Unpriced Ltd",
    }

    # ENRICH: 1 priced (winner), 1 unpriced (gone).
    assert len(result.positions) == 2
    priced = [p for p in result.positions if p.evaluable]
    unpriced_positions = [p for p in result.positions if not p.evaluable]
    assert len(priced) == 1
    assert len(unpriced_positions) == 1
    assert priced[0].stock_name == "Winner Ltd"
    assert priced[0].conviction_count == 2
    assert unpriced_positions[0].stock_name == "Unpriced Ltd"

    # STAGE LOG: one line per stage, in order.
    assert len(result.stage_log) == 4
    assert result.stage_log[0] == "filter: 5 in -> 2 kept, 3 dropped"
    assert result.stage_log[1].startswith("reduce: kept ")
    assert "dropped Expand,History" in result.stage_log[1]
    assert result.stage_log[2] == "transform: 2 holdings -> 5 timeseries rows"
    assert result.stage_log[3] == "enrich: 1 priced, 1 unpriced"


def test_run_pipeline_empty_input():
    provider = FakePriceProvider()
    result = run_pipeline("Nobody", "fii", [], provider)

    assert result.filter_stats.input_count == 0
    assert result.timeseries_rows == []
    assert result.positions == []
    assert result.stage_log[0] == "filter: 0 in -> 0 kept, 0 dropped"
    assert result.stage_log[3] == "enrich: 0 priced, 0 unpriced"
