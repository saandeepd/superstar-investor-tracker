"""Data-listing, enrichment, and config endpoints (Requirements 13.2, 14.3, 8.1, 5.4, 14.1).

* ``GET /api/holdings``, ``/api/deals``, ``/api/funds`` list stored records as
  JSON, accepting optional query filters and preserving each record's flexible
  ``extra_columns`` (Requirements 13.2, 14.3).
* ``POST /api/enrich`` enriches the requested stocks (or every stored stock when
  none are named) via the :class:`~tracker.enrichment.EnrichmentService` and
  returns the resulting :class:`~tracker.enrichment.EnrichmentSummary`
  (Requirement 8.1).
* ``GET /api/config`` returns the current :class:`~tracker.config.AppConfig` and
  ``PUT /api/config`` updates and persists it via the
  :class:`~tracker.config.ConfigManager` (Requirements 5.4, 14.1).

The store, config manager, and enrichment service are resolved through the
``Depends`` providers in :mod:`tracker.api.dependencies` so a test can inject a
temp DB and a fake enrichment service (no network).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from tracker.config import ConfigManager, app_config_from_dict
from tracker.enrichment import EnrichmentService
from tracker.store import DataStore, DealFilters, FundFilters, HoldingFilters

from ..dependencies import (
    get_config_manager,
    get_enrichment_service,
    get_store,
)
from ..schemas import (
    EnrichRequest,
    serialize_config,
    serialize_deal,
    serialize_enrichment_summary,
    serialize_fund,
    serialize_holding,
)

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/holdings")
def list_holdings(
    source: str | None = Query(default=None),
    entity: str | None = Query(default=None),
    stock_id: str | None = Query(default=None),
    reporting_period: str | None = Query(default=None),
    store: DataStore = Depends(get_store),
) -> list[dict[str, Any]]:
    """List stored holdings, optionally filtered (Requirements 13.2, 14.3)."""
    filters = HoldingFilters(
        source=source,
        entity=entity,
        stock_id=stock_id,
        reporting_period=reporting_period,
    )
    return [serialize_holding(row) for row in store.query_holdings(filters)]


@router.get("/deals")
def list_deals(
    source: str | None = Query(default=None),
    entity: str | None = Query(default=None),
    stock_id: str | None = Query(default=None),
    deal_type: str | None = Query(default=None),
    deal_date: date | None = Query(default=None),
    store: DataStore = Depends(get_store),
) -> list[dict[str, Any]]:
    """List stored bulk/block deals, optionally filtered (Requirements 13.2, 14.3)."""
    filters = DealFilters(
        source=source,
        entity=entity,
        stock_id=stock_id,
        deal_type=deal_type,
        deal_date=deal_date,
    )
    return [serialize_deal(row) for row in store.query_deals(filters)]


@router.get("/funds")
def list_funds(
    fund_name: str | None = Query(default=None),
    stock_id: str | None = Query(default=None),
    reporting_period: str | None = Query(default=None),
    store: DataStore = Depends(get_store),
) -> list[dict[str, Any]]:
    """List stored mutual fund holdings, optionally filtered (Requirements 13.2, 14.3)."""
    filters = FundFilters(
        fund_name=fund_name,
        stock_id=stock_id,
        reporting_period=reporting_period,
    )
    return [serialize_fund(row) for row in store.query_funds(filters)]


def _all_stock_ids(store: DataStore) -> list[str]:
    """Collect the distinct stock identifiers across every stored record.

    Used when ``POST /api/enrich`` is called without an explicit ``stock_ids``
    list, so "enrich all stocks" means every stock referenced by a holding,
    deal, or fund record. Order is stable (first-seen) for predictability.
    """
    seen: dict[str, None] = {}
    for row in store.query_holdings():
        seen.setdefault(row.stock_id, None)
    for row in store.query_deals():
        seen.setdefault(row.stock_id, None)
    for row in store.query_funds():
        seen.setdefault(row.stock_id, None)
    return list(seen.keys())


@router.post("/enrich")
def enrich_stocks(
    body: EnrichRequest | None = None,
    store: DataStore = Depends(get_store),
    enrichment_service: EnrichmentService | None = Depends(get_enrichment_service),
) -> dict[str, Any]:
    """Enrich the requested stocks (or all stored stocks) (Requirement 8.1).

    Returns the :class:`~tracker.enrichment.EnrichmentSummary` describing the
    per-stock outcomes. Responds with HTTP 503 when no enrichment service is
    wired into the application.
    """
    if enrichment_service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Enrichment service is not configured.",
        )

    stock_ids = list(body.stock_ids) if body is not None else []
    if not stock_ids:
        stock_ids = _all_stock_ids(store)

    summary = enrichment_service.enrich(stock_ids)
    return serialize_enrichment_summary(summary)


@router.get("/config")
def get_config(
    config_manager: ConfigManager = Depends(get_config_manager),
) -> dict[str, Any]:
    """Return the current application configuration (Requirements 5.4, 14.1)."""
    return serialize_config(config_manager.config)


@router.put("/config")
def update_config(
    body: dict[str, Any] = Body(...),
    config_manager: ConfigManager = Depends(get_config_manager),
) -> dict[str, Any]:
    """Update and persist the application configuration (Requirements 5.4, 14.1).

    The body is a (possibly partial) config document; missing sections fall back
    to their documented defaults. The updated configuration is written to disk
    and returned.
    """
    try:
        config = app_config_from_dict(body)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    config_manager.update(config)
    return serialize_config(config_manager.config)


__all__ = ["router"]
