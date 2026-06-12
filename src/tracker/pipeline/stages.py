"""Explicit pipeline stages for processing superstar holdings.

Each public function here is ONE named stage of the pipeline. They are designed
to be read top-to-bottom in pipeline order and tested in isolation:

1. :func:`filter_holdings`   — FILTER: drop junk/header/empty/no-series rows.
2. :func:`reduce_fields`     — REDUCE: keep only useful fields (drop scraper
   noise like the "Expand"/"History" UI columns) and compute ``yahoo_symbol``.
3. :func:`to_timeseries_rows`— TRANSFORM/NORMALIZE: explode the wide per-quarter
   series into LONG rows (one row per quarter).
4. :func:`enrich_positions`  — ENRICH: attach price-derived returns + conviction.
5. :func:`canonical_stock_key` — NORMALIZE helper for dedup/joining.

:func:`run_pipeline` wires them together and emits a one-line ``stage_log`` entry
per stage.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from tracker.analysis.returns import (
    PriceProvider,
    compute_position_return,
)
from tracker.scraper.superstar import HoldingSeries

if TYPE_CHECKING:
    from sqlalchemy import Engine

    from tracker.pipeline.load import LoadStats


# ---------------------------------------------------------------------------
# Shared helper: yahoo symbol derivation
# ---------------------------------------------------------------------------
def _yahoo_symbol(ticker: str | None, exchange_hint: str | None) -> str | None:
    """Build a yfinance symbol ``"{ticker}.{exchange}"`` or ``None``.

    Trendlyne tickers are NSE symbols, so the exchange hint defaults to ``NS``
    when absent. Returns ``None`` when there is no ticker to anchor on.
    """
    if not ticker:
        return None
    return f"{ticker}.{exchange_hint or 'NS'}"


# ===========================================================================
# 1. FILTER
# ===========================================================================
# Header/total rows that Trendlyne (and many scraped grids) inject; matched
# case-insensitively against the stock name.
_JUNK_NAMES = {"total", "grand total"}


@dataclass
class FilterStats:
    """Bookkeeping for the FILTER stage.

    ``drop_reasons`` maps a reason label to how many rows were dropped for it,
    so a caller can see *why* rows fell out (e.g. ``{"blank_name": 1,
    "junk_row": 2, "no_series": 1}``).
    """

    input_count: int
    kept_count: int
    dropped_count: int
    drop_reasons: dict[str, int] = field(default_factory=dict)


def filter_holdings(
    holdings: list[HoldingSeries],
) -> tuple[list[HoldingSeries], FilterStats]:
    """FILTER stage: drop rows that are not real holdings.

    A row is dropped when:

    - its ``stock_name`` is empty/blank (reason ``"blank_name"``),
    - its ``stock_name`` is a header/total row such as "Total" / "Grand Total",
      matched case-insensitively after stripping (reason ``"junk_row"``),
    - it has NO quarter series at all (reason ``"no_series"``).

    Returns the kept rows plus a :class:`FilterStats` with per-reason counts.
    """
    kept: list[HoldingSeries] = []
    reasons: dict[str, int] = {}

    def _drop(reason: str) -> None:
        reasons[reason] = reasons.get(reason, 0) + 1

    for h in holdings:
        name = (h.stock_name or "").strip()
        if not name:
            _drop("blank_name")
            continue
        if name.lower() in _JUNK_NAMES:
            _drop("junk_row")
            continue
        if not h.series:
            _drop("no_series")
            continue
        kept.append(h)

    stats = FilterStats(
        input_count=len(holdings),
        kept_count=len(kept),
        dropped_count=len(holdings) - len(kept),
        drop_reasons=reasons,
    )
    return kept, stats


# ===========================================================================
# 2. REDUCE
# ===========================================================================
@dataclass
class CleanHolding:
    """A reduced holding carrying ONLY the fields downstream stages need.

    The scraper's structured extractor already excluded the table's UI-only
    columns ("Expand" and "History"), so there are no literal noise columns to
    strip here. The REDUCE stage makes that explicit: it keeps a curated set of
    useful fields and deliberately drops everything else (the Expand/History
    noise included). ``series`` is reduced to ``(quarter_key, holding_pct)``
    pairs — quarter-end dates are not needed past the enrich stage, which
    operates on the original :class:`HoldingSeries`.
    """

    stock_name: str
    ticker: str | None
    yahoo_symbol: str | None
    holding_value_cr: float | None
    qty_held: float | None
    latest_change_pct: float | None
    latest_holding_pct: float | None
    is_active: bool
    entry_quarter_key: str | None
    series: list[tuple[str, float | None]] = field(default_factory=list)


def reduce_fields(holding: HoldingSeries) -> CleanHolding:
    """REDUCE stage: keep only useful fields and compute ``yahoo_symbol``.

    Noise note: the UI-only "Expand" and "History" columns are NOT present on
    :class:`HoldingSeries` (the structured extractor in
    :mod:`tracker.scraper.superstar` dropped them at scrape time). This stage
    formalizes the reduction by projecting onto a curated :class:`CleanHolding`
    and discarding any field not listed there.
    """
    entry = holding.entry_quarter
    return CleanHolding(
        stock_name=holding.stock_name,
        ticker=holding.ticker,
        yahoo_symbol=_yahoo_symbol(holding.ticker, holding.exchange_hint),
        holding_value_cr=holding.holding_value_cr,
        qty_held=holding.qty_held,
        latest_change_pct=holding.latest_change_pct,
        latest_holding_pct=holding.latest_holding_pct,
        is_active=holding.is_active,
        entry_quarter_key=entry.quarter_key if entry is not None else None,
        series=[(q.quarter_key, q.holding_pct) for q in holding.series],
    )


# ===========================================================================
# 3. TRANSFORM / NORMALIZE to long format
# ===========================================================================
@dataclass
class TimeseriesRow:
    """One LONG-format row: a single investor/stock/quarter observation."""

    investor: str
    category: str
    stock_name: str
    ticker: str | None
    quarter_key: str
    holding_pct: float
    qty: float | None
    value_cr: float | None


def to_timeseries_rows(
    investor: str, category: str, clean: CleanHolding
) -> list[TimeseriesRow]:
    """TRANSFORM stage: explode a wide quarter series into LONG rows.

    Produces one :class:`TimeseriesRow` per quarter that has a non-``None``
    holding %, tagging each with the ``investor`` and ``category``. Quarters
    with a missing holding (``None``) are skipped — they carry no observation.

    ``qty`` and ``value_cr`` reflect the holding's latest snapshot values
    (the scraped grid only reports a single qty/value per stock, not per
    quarter), so the same values are attached to each emitted quarter row.
    """
    rows: list[TimeseriesRow] = []
    for quarter_key, holding_pct in clean.series:
        if holding_pct is None:
            continue
        rows.append(
            TimeseriesRow(
                investor=investor,
                category=category,
                stock_name=clean.stock_name,
                ticker=clean.ticker,
                quarter_key=quarter_key,
                holding_pct=holding_pct,
                qty=clean.qty_held,
                value_cr=clean.holding_value_cr,
            )
        )
    return rows


# ===========================================================================
# 4. ENRICH
# ===========================================================================
@dataclass
class EnrichedPosition:
    """A holding enriched with price-derived returns + conviction.

    ``evaluable`` is ``False`` when no return could be computed (no price data /
    not priceable). In that case the price/return fields are ``None`` but the
    record is still emitted so the holding is never silently lost.
    """

    investor: str
    category: str
    stock_name: str
    ticker: str | None
    yahoo_symbol: str | None
    status: str | None
    entry_quarter_key: str | None
    entry_price: float | None
    exit_price: float | None
    total_return_pct: float | None
    cagr_pct: float | None
    holding_days: int | None
    latest_holding_pct: float | None
    holding_value_cr: float | None
    conviction_count: int
    evaluable: bool


def enrich_positions(
    investor: str,
    category: str,
    holdings: list[HoldingSeries],
    price_provider: PriceProvider,
    conviction_counts: dict[str, int] | None = None,
) -> list[EnrichedPosition]:
    """ENRICH stage: attach returns + conviction to each holding.

    Design note (signature choice): this stage operates on the ORIGINAL
    :class:`HoldingSeries` list rather than on :class:`CleanHolding`. This is the
    cleanest approach because :func:`compute_position_return` needs each
    quarter's ``quarter_end`` date (for the 45-day investable-lag price lookups)
    and the ``exchange_hint`` — information the REDUCE stage intentionally drops
    from :class:`CleanHolding`. Reconstructing a faithful ``HoldingSeries`` from
    a ``CleanHolding`` would mean re-deriving those dates, so we keep the
    pristine source instead. ``yahoo_symbol`` is recomputed here from the same
    rule the REDUCE stage uses, keeping the two consistent.

    Positions that cannot be priced (``compute_position_return`` returns
    ``None``) are still emitted with ``evaluable=False`` and ``None`` price/
    return fields, so no holding is dropped — it is merely marked unpriced.

    ``conviction_count`` comes from ``conviction_counts.get(stock_name, 1)``:
    how many investors hold the stock (defaults to 1 = this investor only).
    """
    counts = conviction_counts or {}
    positions: list[EnrichedPosition] = []

    for holding in holdings:
        yahoo_symbol = _yahoo_symbol(holding.ticker, holding.exchange_hint)
        conviction = counts.get(holding.stock_name, 1)
        ret = compute_position_return(holding, price_provider)

        if ret is None:
            # Unpriced: keep the record but mark it not evaluable.
            entry = holding.entry_quarter
            positions.append(
                EnrichedPosition(
                    investor=investor,
                    category=category,
                    stock_name=holding.stock_name,
                    ticker=holding.ticker,
                    yahoo_symbol=yahoo_symbol,
                    status=None,
                    entry_quarter_key=entry.quarter_key if entry else None,
                    entry_price=None,
                    exit_price=None,
                    total_return_pct=None,
                    cagr_pct=None,
                    holding_days=None,
                    latest_holding_pct=holding.latest_holding_pct,
                    holding_value_cr=holding.holding_value_cr,
                    conviction_count=conviction,
                    evaluable=False,
                )
            )
            continue

        positions.append(
            EnrichedPosition(
                investor=investor,
                category=category,
                stock_name=ret.stock_name,
                ticker=ret.ticker,
                yahoo_symbol=yahoo_symbol,
                status=ret.status,
                entry_quarter_key=ret.entry_quarter_key,
                entry_price=ret.entry_price,
                exit_price=ret.exit_price,
                total_return_pct=ret.total_return_pct,
                cagr_pct=ret.cagr_pct,
                holding_days=ret.holding_days,
                latest_holding_pct=ret.latest_holding_pct,
                holding_value_cr=holding.holding_value_cr,
                conviction_count=conviction,
                evaluable=True,
            )
        )

    return positions


# ===========================================================================
# 5. NORMALIZE helper
# ===========================================================================
_WS = re.compile(r"\s+")


def canonical_stock_key(stock_name: str) -> str:
    """NORMALIZE helper: a canonical key for dedup/joining across investors.

    Lowercases, strips leading/trailing whitespace, and collapses internal
    whitespace runs to a single space, so cosmetically different spellings of
    the same name (extra spaces, casing) join cleanly.
    """
    return _WS.sub(" ", (stock_name or "").strip().lower())


# ===========================================================================
# Orchestration
# ===========================================================================
@dataclass
class PipelineResult:
    """The output of :func:`run_pipeline`.

    ``stage_log`` holds one human-readable line per stage for quick inspection.
    """

    filter_stats: FilterStats
    timeseries_rows: list[TimeseriesRow]
    positions: list[EnrichedPosition]
    load_stats: "LoadStats | None" = None
    stage_log: list[str] = field(default_factory=list)


def run_pipeline(
    investor: str,
    category: str,
    holdings: list[HoldingSeries],
    price_provider: PriceProvider,
    conviction_counts: dict[str, int] | None = None,
    load_to_db: "Engine | None" = None,
) -> PipelineResult:
    """Run the full pipeline: filter -> reduce -> (transform + enrich) -> load.

    Returns a :class:`PipelineResult` with the filter stats, the LONG-format
    timeseries rows, the enriched positions, and a ``stage_log`` summarizing
    each stage.

    When ``load_to_db`` is a SQLAlchemy :class:`~sqlalchemy.Engine`, the load
    stage persists timeseries rows and positions to the database.
    """
    stage_log: list[str] = []

    # --- FILTER -----------------------------------------------------------
    kept, stats = filter_holdings(holdings)
    stage_log.append(
        f"filter: {stats.input_count} in -> {stats.kept_count} kept, "
        f"{stats.dropped_count} dropped"
    )

    # --- REDUCE -----------------------------------------------------------
    cleans = [reduce_fields(h) for h in kept]
    stage_log.append(
        f"reduce: kept {len(CleanHolding.__dataclass_fields__)} fields/row, "
        f"dropped Expand,History"
    )

    # --- TRANSFORM (wide -> long) ----------------------------------------
    timeseries_rows: list[TimeseriesRow] = []
    for clean in cleans:
        timeseries_rows.extend(to_timeseries_rows(investor, category, clean))
    stage_log.append(
        f"transform: {len(cleans)} holdings -> {len(timeseries_rows)} "
        f"timeseries rows"
    )

    # --- ENRICH (operates on the original kept HoldingSeries) -------------
    positions = enrich_positions(
        investor, category, kept, price_provider, conviction_counts
    )
    priced = sum(1 for p in positions if p.evaluable)
    unpriced = len(positions) - priced
    stage_log.append(f"enrich: {priced} priced, {unpriced} unpriced")

    # --- LOAD (optional) --------------------------------------------------
    load_stats = None
    if load_to_db is not None:
        from tracker.pipeline.load import LoadStats as _LoadStats
        from tracker.pipeline.load import load_positions, load_timeseries

        ts_stats = load_timeseries(timeseries_rows, load_to_db)
        pos_stats = load_positions(positions, load_to_db)
        load_stats = _LoadStats(
            inserted=ts_stats.inserted + pos_stats.inserted,
            updated=ts_stats.updated + pos_stats.updated,
            total=ts_stats.total + pos_stats.total,
        )
        stage_log.append(
            f"load: {load_stats.inserted} inserted, {load_stats.updated} updated "
            f"({load_stats.total} total)"
        )

    return PipelineResult(
        filter_stats=stats,
        timeseries_rows=timeseries_rows,
        positions=positions,
        load_stats=load_stats,
        stage_log=stage_log,
    )


__all__ = [
    "FilterStats",
    "CleanHolding",
    "TimeseriesRow",
    "EnrichedPosition",
    "PipelineResult",
    "filter_holdings",
    "reduce_fields",
    "to_timeseries_rows",
    "enrich_positions",
    "canonical_stock_key",
    "run_pipeline",
]
