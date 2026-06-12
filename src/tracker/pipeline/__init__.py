"""Explicit, staged data-processing pipeline for superstar holdings.

This package turns raw scraped :class:`~tracker.scraper.superstar.HoldingSeries`
rows into clean, normalized, enriched data through a sequence of EXPLICIT,
separately-testable stages::

    filter -> reduce -> transform/normalize -> enrich -> (normalize key) -> load

Each stage is a clearly-named function in :mod:`tracker.pipeline.stages`. They
are pure where possible (filter/reduce/transform/canonical_stock_key take data
in and return data out with no side effects); only :func:`enrich_positions`
touches a price provider, and even that is injected so it stays testable with a
fake. :func:`run_pipeline` orchestrates the stages and returns a
:class:`PipelineResult` plus a human-readable ``stage_log``.
"""

from __future__ import annotations

from tracker.pipeline.load import (
    LoadStats,
    ensure_stock,
    load_mf_monthly,
    load_positions,
    load_timeseries,
)
from tracker.pipeline.stages import (
    CleanHolding,
    EnrichedPosition,
    FilterStats,
    PipelineResult,
    TimeseriesRow,
    canonical_stock_key,
    enrich_positions,
    filter_holdings,
    reduce_fields,
    run_pipeline,
    to_timeseries_rows,
)
from tracker.scraper.mutual_fund import MFHoldingRow

__all__ = [
    "CleanHolding",
    "EnrichedPosition",
    "FilterStats",
    "LoadStats",
    "MFHoldingRow",
    "PipelineResult",
    "TimeseriesRow",
    "canonical_stock_key",
    "enrich_positions",
    "ensure_stock",
    "filter_holdings",
    "load_mf_monthly",
    "load_positions",
    "load_timeseries",
    "reduce_fields",
    "run_pipeline",
    "to_timeseries_rows",
]
