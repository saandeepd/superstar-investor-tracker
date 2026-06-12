"""Request models and JSON serialization for the API_Server.

The collection and run-status endpoints exchange small, well-defined shapes:

* :class:`CollectRequest` is the ``POST /api/collect`` body - a single
  ``source`` name plus optional ``validation`` and ``force`` flags
  (Requirements 13.1, 14.2).
* :func:`serialize_run_status` renders the orchestrator's *actual*
  :class:`~tracker.orchestrator.RunStatus` (per-source state, counts, and
  isolated errors) to plain JSON-friendly data so ``GET /api/runs/{run_id}``
  always reflects the real run state (Requirement 13.4).

``source`` parsing is tolerant of case and a couple of common spellings so the
Web_UI can send human-friendly values; :func:`parse_source` maps a name onto a
:class:`~tracker.models.SourceType` and raises :class:`ValueError` for an
unknown source.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field

from tracker.ai import AIAnalysisResult
from tracker.config import AppConfig, to_dict
from tracker.enrichment import EnrichmentItemResult, EnrichmentSummary
from tracker.models import (
    CombinationEntry,
    CombinationResult,
    IndustryCount,
    IndustryFocusResult,
    SourceType,
    SuccessRateResult,
)
from tracker.orchestrator import RunStatus, SourceResult, TargetError
from tracker.store import BulkDeal, Holding, MutualFundHolding

# Tolerant aliases the API accepts for a source name, mapped to SourceType.
# The canonical SourceType values are accepted directly (case-insensitively);
# these add a few human-friendly spellings the UI might send.
_SOURCE_ALIASES: dict[str, SourceType] = {
    "individual": SourceType.INDIVIDUAL,
    "institutional": SourceType.INSTITUTIONAL,
    "fii": SourceType.FII,
    "bulk_block": SourceType.BULK_BLOCK,
    "bulkblock": SourceType.BULK_BLOCK,
    "bulk-block": SourceType.BULK_BLOCK,
    "bulk_block_deals": SourceType.BULK_BLOCK,
    "deals": SourceType.BULK_BLOCK,
    "mutual_fund": SourceType.MUTUAL_FUND,
    "mutualfund": SourceType.MUTUAL_FUND,
    "mutual-fund": SourceType.MUTUAL_FUND,
    "fund": SourceType.MUTUAL_FUND,
    "funds": SourceType.MUTUAL_FUND,
}


def parse_source(name: str) -> SourceType:
    """Map a (tolerant) source name onto a :class:`SourceType`.

    Accepts the canonical enum values (case-insensitively) and the common
    aliases in :data:`_SOURCE_ALIASES`. Raises :class:`ValueError` with the set
    of accepted values when ``name`` is not recognized.
    """
    key = (name or "").strip().lower()
    if key in _SOURCE_ALIASES:
        return _SOURCE_ALIASES[key]
    raise ValueError(
        f"Unknown source {name!r}. Expected one of: "
        + ", ".join(sorted({s.value for s in SourceType}))
    )


class CollectRequest(BaseModel):
    """Body of ``POST /api/collect`` (Requirements 13.1, 14.2).

    A single ``source`` name selects which source to collect; ``validation``
    restricts collection to the configured validation subset; ``force``
    requests a refresh that the scheduler still reconciles against currentness.
    """

    source: str = Field(..., description="Source to collect (e.g. 'individual').")
    validation: bool = Field(
        default=False, description="Collect only the configured validation subset."
    )
    force: bool = Field(
        default=False, description="Request a forced refresh (reconciled by cadence)."
    )


class EnrichRequest(BaseModel):
    """Body of ``POST /api/enrich`` (Requirement 8.1).

    ``stock_ids`` names the stocks to enrich; when it is empty (or omitted) the
    endpoint enriches every stock that appears in the stored records.
    """

    stock_ids: list[str] = Field(
        default_factory=list,
        description="Stock identifiers to enrich; empty means all stored stocks.",
    )


class AIAnalyzeRequest(BaseModel):
    """Body of ``POST /api/ai/analyze`` (Requirements 12.4, 12.5).

    ``prompt`` is the natural-language instruction/question; ``context`` carries
    the structured stock data the provider should reason over; ``analysis_type``
    optionally labels the kind of analysis requested. The endpoint is safe to
    call whether or not a provider is configured - it always returns a result
    (never raises) so non-AI functionality is unaffected (Requirement 12.4).
    """

    prompt: str = Field(..., description="Instruction/question for the AI provider.")
    context: dict[str, Any] = Field(
        default_factory=dict,
        description="Structured stock data the provider should reason over.",
    )
    analysis_type: str | None = Field(
        default=None, description="Optional label for the kind of analysis."
    )


def _iso(value: datetime | date | None) -> str | None:
    """Render a date/datetime as an ISO-8601 string, or ``None``."""
    return value.isoformat() if value is not None else None


def serialize_holding(row: Holding) -> dict[str, Any]:
    """Serialize a HOLDINGS row to JSON, including its flexible columns (13.2)."""
    return {
        "id": row.id,
        "source": row.source,
        "entity": row.entity,
        "stock_id": row.stock_id,
        "reporting_period": row.reporting_period,
        "extra_columns": dict(row.extra_columns) if row.extra_columns else {},
        "scraped_at": _iso(row.scraped_at),
    }


def serialize_deal(row: BulkDeal) -> dict[str, Any]:
    """Serialize a BULK_DEALS row to JSON, including its flexible columns (13.2)."""
    return {
        "id": row.id,
        "source": row.source,
        "entity": row.entity,
        "stock_id": row.stock_id,
        "deal_type": row.deal_type,
        "quantity": row.quantity,
        "price": row.price,
        "deal_date": _iso(row.deal_date),
        "extra_columns": dict(row.extra_columns) if row.extra_columns else {},
        "shareholding_overview": (
            dict(row.shareholding_overview)
            if row.shareholding_overview
            else None
        ),
    }


def serialize_fund(row: MutualFundHolding) -> dict[str, Any]:
    """Serialize a MUTUAL_FUND_HOLDINGS row to JSON, with flexible columns (13.2)."""
    return {
        "id": row.id,
        "fund_name": row.fund_name,
        "stock_id": row.stock_id,
        "holding_change": row.holding_change,
        "reporting_period": row.reporting_period,
        "extra_columns": dict(row.extra_columns) if row.extra_columns else {},
    }


def serialize_enrichment_item(item: EnrichmentItemResult) -> dict[str, Any]:
    """Serialize a single per-stock enrichment outcome."""
    return {
        "stock_id": item.stock_id,
        "yahoo_symbol": item.yahoo_symbol,
        "status": item.status.value,
        "message": item.message,
    }


def serialize_enrichment_summary(summary: EnrichmentSummary) -> dict[str, Any]:
    """Serialize an :class:`EnrichmentSummary` to JSON (Requirement 8.1)."""
    return {
        "total": summary.total,
        "enriched": summary.enriched,
        "no_data": summary.no_data,
        "errors": summary.errors,
        "completed": summary.completed,
        "details": [serialize_enrichment_item(d) for d in summary.details],
    }


def serialize_config(config: AppConfig) -> dict[str, Any]:
    """Serialize the application configuration to plain JSON data (5.4, 14.1)."""
    return to_dict(config)


def serialize_ai_result(result: AIAnalysisResult) -> dict[str, Any]:
    """Serialize an :class:`AIAnalysisResult` to JSON (Requirements 12.4, 12.5).

    Carries the ``ok`` flag, the analysis ``content`` (empty when not ``ok``),
    and a human-readable ``message`` - the "AI not configured" notice when no
    provider is set (Requirement 12.4) or the failure reason when a configured
    provider fails terminally (Requirement 12.5). Either way this is a plain
    result payload, never an error response, so non-AI functionality is
    unaffected.
    """
    return {
        "ok": result.ok,
        "content": result.content,
        "message": result.message,
    }


def serialize_industry_count(count: IndustryCount) -> dict[str, Any]:
    """Serialize a single ``(industry, count)`` pair."""
    return {"industry": count.industry, "count": count.count}


def serialize_industry_focus(result: IndustryFocusResult) -> dict[str, Any]:
    """Serialize an :class:`IndustryFocusResult` to JSON (Requirements 9.1, 13.3).

    Includes the per-industry counts, the conserved ``total``, the reporting
    period the analysis was restricted to (if any), and the explanatory message
    surfaced when no holdings pass the filter (Requirement 9.3).
    """
    return {
        "counts": [serialize_industry_count(c) for c in result.counts],
        "total": result.total,
        "reporting_period": result.reporting_period,
        "message": result.message,
    }


def serialize_success_rate(result: SuccessRateResult) -> dict[str, Any]:
    """Serialize a :class:`SuccessRateResult` to JSON (Requirements 10.1, 13.3).

    Reports the computed rate and the evaluable/excluded/success counts, and
    surfaces the formula parameters used - ``positive_return_threshold`` and
    ``holding_window_days`` - alongside the result so the Web_UI can display the
    success-rate definition next to the value (Requirement 10.4, 13.3).
    """
    return {
        "superstar": result.superstar,
        "success_rate": result.success_rate,
        "evaluable_count": result.evaluable_count,
        "excluded_count": result.excluded_count,
        "success_count": result.success_count,
        "formula": {
            "positive_return_threshold": result.positive_return_threshold,
            "holding_window_days": result.holding_window_days,
        },
        "message": result.message,
    }


def serialize_combination_entry(entry: CombinationEntry) -> dict[str, Any]:
    """Serialize a single ranked combination entry."""
    return {
        "superstars": list(entry.superstars),
        "common_pick_count": entry.common_pick_count,
        "evaluable_count": entry.evaluable_count,
        "success_count": entry.success_count,
        "success_rate": entry.success_rate,
    }


def serialize_combination(result: CombinationResult) -> dict[str, Any]:
    """Serialize a :class:`CombinationResult` to JSON (Requirements 11.1, 13.3).

    Lists the ranked combination entries (descending by success rate) and the
    formula parameters used - the ``min_common_picks`` filter,
    ``positive_return_threshold``, and ``holding_window_days`` - so the result
    is fully transparent in the Web_UI (Requirement 13.3).
    """
    return {
        "combinations": [
            serialize_combination_entry(e) for e in result.combinations
        ],
        "formula": {
            "min_common_picks": result.min_common_picks,
            "positive_return_threshold": result.positive_return_threshold,
            "holding_window_days": result.holding_window_days,
        },
        "message": result.message,
    }


def serialize_target_error(error: TargetError) -> dict[str, Any]:
    """Serialize one isolated per-target failure."""
    return {"target": error.target, "message": error.message}


def serialize_source_result(result: SourceResult) -> dict[str, Any]:
    """Serialize a single source's live progress/outcome within a run."""
    return {
        "source": result.source.value,
        "state": result.state.value,
        "reason": result.reason,
        "targets_processed": result.targets_processed,
        "targets_succeeded": result.targets_succeeded,
        "targets_failed": result.targets_failed,
        "records_upserted": result.records_upserted,
        "errors": [serialize_target_error(e) for e in result.errors],
        "completed_at": _iso(result.completed_at),
    }


def serialize_run_status(status: RunStatus) -> dict[str, Any]:
    """Serialize the orchestrator's actual run status to JSON (Requirement 13.4).

    Includes the run-level state and flags, per-source results (state, counts,
    and isolated errors), and the aggregate record/error totals so a poller
    sees the real, current state of the run.
    """
    return {
        "run_id": status.run_id,
        "state": status.state.value,
        "is_running": status.is_running,
        "validation": status.validation,
        "force": status.force,
        "sources": [s.value for s in status.sources],
        "started_at": _iso(status.started_at),
        "finished_at": _iso(status.finished_at),
        "total_records": status.total_records,
        "total_errors": status.total_errors,
        "source_results": {
            key: serialize_source_result(result)
            for key, result in status.source_results.items()
        },
    }


__all__ = [
    "CollectRequest",
    "EnrichRequest",
    "AIAnalyzeRequest",
    "parse_source",
    "serialize_run_status",
    "serialize_source_result",
    "serialize_target_error",
    "serialize_holding",
    "serialize_deal",
    "serialize_fund",
    "serialize_enrichment_item",
    "serialize_enrichment_summary",
    "serialize_config",
    "serialize_ai_result",
    "serialize_industry_count",
    "serialize_industry_focus",
    "serialize_success_rate",
    "serialize_combination_entry",
    "serialize_combination",
]
