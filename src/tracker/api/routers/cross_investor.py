"""Cross-investor analytics endpoints (Requirements 14.3, 15.4-15.6, 16.1-16.5).

* ``GET /api/analysis/scorecard`` — investor scorecard with survivorship bias caveat.
* ``GET /api/analysis/consensus`` — consensus picks ranked by conviction count.
* ``GET /api/analysis/overlap`` — portfolio overlap (Jaccard) between two investors.
* ``GET /api/analysis/consensus-backtest`` — backtest consensus vs. single-investor picks.
* ``GET /api/analysis/quarterly-changes`` — quarterly position changes for an investor.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from tracker.analysis.cross_investor import (
    consensus_backtest,
    consensus_picks,
    investor_scorecard_from_db,
    portfolio_overlap,
    quarterly_changes,
)
from tracker.store import DataStore

from ..dependencies import get_store

router = APIRouter(prefix="/api/analysis", tags=["cross-investor"])

SURVIVORSHIP_BIAS_CAVEAT = (
    "Scorecard metrics are subject to survivorship bias: only positions with "
    "available price data are evaluated. Positions lacking market data are "
    "excluded, which may overstate or understate true performance."
)


@router.get("/scorecard")
def scorecard(
    investor: str = Query(..., description="Investor name to generate scorecard for."),
    store: DataStore = Depends(get_store),
) -> dict[str, Any]:
    """Investor scorecard with survivorship bias caveat (Requirements 14.3, 14.4)."""
    result = investor_scorecard_from_db(store.engine, investor)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No positions found for investor '{investor}'.",
        )
    data = asdict(result)
    data["survivorship_bias_caveat"] = SURVIVORSHIP_BIAS_CAVEAT
    return data


@router.get("/consensus")
def consensus(
    store: DataStore = Depends(get_store),
) -> dict[str, Any]:
    """Consensus picks ranked by conviction count (Requirement 15.4)."""
    picks = consensus_picks(store.engine)
    return {
        "picks": [asdict(p) for p in picks],
        "total": len(picks),
    }


@router.get("/overlap")
def overlap(
    investor_a: str = Query(..., description="First investor name."),
    investor_b: str = Query(..., description="Second investor name."),
    store: DataStore = Depends(get_store),
) -> dict[str, Any]:
    """Portfolio overlap between two investors (Requirement 15.5)."""
    result = portfolio_overlap(store.engine, investor_a, investor_b)
    return asdict(result)


@router.get("/consensus-backtest")
def consensus_backtest_endpoint(
    store: DataStore = Depends(get_store),
) -> dict[str, Any]:
    """Backtest consensus vs. single-investor picks (Requirement 15.6)."""
    result = consensus_backtest(store.engine)
    return asdict(result)


@router.get("/quarterly-changes")
def quarterly_changes_endpoint(
    investor: str = Query(..., description="Investor name."),
    store: DataStore = Depends(get_store),
) -> dict[str, Any]:
    """Quarterly position changes for an investor (Requirements 16.1-16.5)."""
    changes = quarterly_changes(store.engine, investor)
    return {
        "investor": investor,
        "changes": [asdict(c) for c in changes],
        "total": len(changes),
    }


__all__ = ["router"]
