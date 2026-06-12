"""Collection and run-status endpoints (Requirements 13.1, 13.4, 14.2).

* ``POST /api/collect`` starts a Collection_Run as a background task via the
  orchestrator and returns its ``run_id`` with HTTP 202 Accepted. The body
  selects the source and the ``validation`` / ``force`` modes (Requirements
  13.1, 14.2).
* ``GET /api/runs/{run_id}`` returns the orchestrator's *actual* run status -
  the live per-source state, counts, and isolated errors - or 404 when the
  ``run_id`` is unknown (Requirement 13.4).

The orchestrator is resolved through the :func:`get_orchestrator` dependency so
it can be wired to a temp DB and a fake scraper in tests.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from tracker.orchestrator import CollectionOrchestrator

from ..dependencies import get_orchestrator
from ..schemas import CollectRequest, parse_source, serialize_run_status

router = APIRouter(prefix="/api", tags=["collection"])


@router.post("/collect", status_code=status.HTTP_202_ACCEPTED)
def start_collection(
    body: CollectRequest,
    orchestrator: CollectionOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Start a Collection_Run and return its ``run_id`` (Requirements 13.1, 14.2).

    The run executes in the background; the response is returned immediately
    with HTTP 202 so the Web_UI can begin polling ``GET /api/runs/{run_id}``.
    An unknown source name yields HTTP 400.
    """
    try:
        source = parse_source(body.source)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    run_id = orchestrator.start(
        source, validation=body.validation, force=body.force
    )
    return {
        "run_id": run_id,
        "source": source.value,
        "validation": body.validation,
        "force": body.force,
    }


@router.get("/runs/{run_id}")
def get_run_status(
    run_id: str,
    orchestrator: CollectionOrchestrator = Depends(get_orchestrator),
) -> dict[str, Any]:
    """Return the actual orchestrator status for ``run_id`` (Requirement 13.4).

    Responds with HTTP 404 when no run with that id exists.
    """
    run_status = orchestrator.get_status(run_id)
    if run_status is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No collection run with id {run_id!r}.",
        )
    return serialize_run_status(run_status)


__all__ = ["router"]
