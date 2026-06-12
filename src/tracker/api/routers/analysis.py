"""Analysis endpoints (Requirements 9.1, 10.1, 11.1, 13.3).

* ``GET /api/analysis/industry-focus`` aggregates holdings by industry, with an
  optional ``period`` filter (e.g. ``2024-Q1``), and returns the per-industry
  counts plus the conserved total (Requirements 9.1, 9.2, 9.3, 13.3).
* ``GET /api/analysis/success-rate`` computes a Superstar's stock-pick success
  rate using the configured :class:`~tracker.config.AnalysisConfig`, and returns
  the rate together with the *formula parameters used* -
  ``positive_return_threshold`` and ``holding_window_days`` - so the Web_UI can
  display the definition alongside the value (Requirements 10.1, 10.4, 13.3).
* ``GET /api/analysis/combinations`` ranks combinations of the supplied
  Superstars by the success rate of their common picks, optionally filtered by a
  minimum number of common picks, and returns the ranked entries plus the
  formula parameters used (Requirements 11.1, 11.2, 11.3, 13.3).

The Analysis_Engine is resolved through :func:`get_analysis_engine` (built from
the store's engine) and the analysis parameters through the
:class:`~tracker.config.ConfigManager`, so tests can inject a pre-seeded engine
and a known config (no network, no scraping).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from tracker.analysis import AnalysisEngine
from tracker.config import ConfigManager
from tracker.models import ReportingPeriod

from ..dependencies import get_analysis_engine, get_config_manager
from ..schemas import (
    serialize_combination,
    serialize_industry_focus,
    serialize_success_rate,
)

router = APIRouter(prefix="/api/analysis", tags=["analysis"])


@router.get("/industry-focus")
def industry_focus(
    period: str | None = Query(
        default=None,
        description="Optional reporting period filter, e.g. '2024-Q1' or '2024-03'.",
    ),
    engine: AnalysisEngine = Depends(get_analysis_engine),
) -> dict[str, Any]:
    """Aggregate holdings by industry (Requirements 9.1, 9.2, 9.3, 13.3).

    When ``period`` is supplied it restricts the analysis to that reporting
    period; an unparseable period yields HTTP 400. The response carries the
    per-industry counts, the conserved total, the period used, and an
    explanatory message when no holdings pass the filter.
    """
    reporting_period: ReportingPeriod | None = None
    if period is not None:
        try:
            reporting_period = ReportingPeriod.parse(period)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

    result = engine.industry_focus(reporting_period)
    return serialize_industry_focus(result)


@router.get("/success-rate")
def success_rate(
    superstar: str = Query(
        ..., description="The Superstar whose pick success rate to compute."
    ),
    engine: AnalysisEngine = Depends(get_analysis_engine),
    config_manager: ConfigManager = Depends(get_config_manager),
) -> dict[str, Any]:
    """Compute a Superstar's success rate (Requirements 10.1, 10.4, 13.3).

    Uses the configured :class:`~tracker.config.AnalysisConfig` (positive-return
    threshold and holding window) and surfaces those formula parameters in the
    response alongside the computed rate so the result is fully transparent.
    """
    result = engine.investor_success_rate(
        superstar, config_manager.analysis_config()
    )
    return serialize_success_rate(result)


@router.get("/combinations")
def combinations(
    superstars: list[str] = Query(
        default_factory=list,
        description="Superstars to combine; repeat the param for each.",
    ),
    min_common_picks: int | None = Query(
        default=None,
        ge=0,
        description="Exclude combinations with fewer than this many common picks.",
    ),
    engine: AnalysisEngine = Depends(get_analysis_engine),
    config_manager: ConfigManager = Depends(get_config_manager),
) -> dict[str, Any]:
    """Rank investor combinations by common-pick success rate (Req 11.1, 13.3).

    Evaluates every combination of size >= 2 of the supplied ``superstars``,
    ranks them by success rate descending, optionally filtering by
    ``min_common_picks``, and returns the ranked entries plus the formula
    parameters used (the minimum, threshold, and holding window).
    """
    result = engine.combination_success_rate(
        superstars,
        config_manager.analysis_config(),
        min_common_picks=min_common_picks,
    )
    return serialize_combination(result)


__all__ = ["router"]
