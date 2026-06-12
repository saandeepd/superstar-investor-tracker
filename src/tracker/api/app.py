"""FastAPI application factory for the API_Server.

:func:`create_app` builds the FastAPI instance, mounts the routers, and stores
the :class:`~tracker.api.dependencies.AppDependencies` bundle on ``app.state``
so endpoints (and tests) can reach the orchestrator and its collaborators.

The app itself does not bind a socket - binding to ``127.0.0.1`` only is the
responsibility of the server entry point (:func:`tracker.api.server.run`,
defaulting ``host`` to loopback), satisfying the local-only requirement
(Requirements 13.5; loopback binding asserted by task 14.6).

Tests construct the app with a pre-built :class:`AppDependencies` (an
orchestrator wired to a temp DB and a fake scraper); production callers pass a
``db_path`` (and optional ``config_path``) and let :func:`build_dependencies`
wire the real components.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

from tracker.orchestrator import TargetProvider

from .dependencies import AppDependencies, build_dependencies
from .routers import (
    analysis_router,
    collection_router,
    cross_investor_router,
    data_router,
    system_router,
)
from .static import mount_spa

API_TITLE = "Superstar Investor Tracker"
API_VERSION = "0.1.0"


def create_app(
    *,
    dependencies: AppDependencies | None = None,
    db_path: str | Path | None = None,
    config_path: str | Path | None = None,
    target_provider: TargetProvider | None = None,
) -> FastAPI:
    """Build the FastAPI application.

    Provide either a pre-built ``dependencies`` bundle (preferred in tests) or a
    ``db_path`` (and optional ``config_path``) from which the production wiring
    is constructed. The chosen bundle is stored on ``app.state.dependencies``
    and consumed by the endpoints through the ``Depends`` providers, so it can
    also be swapped/overridden per test.
    """
    if dependencies is None:
        if db_path is None:
            raise ValueError(
                "create_app requires either 'dependencies' or 'db_path'."
            )
        dependencies = build_dependencies(
            db_path=db_path,
            config_path=config_path,
            target_provider=target_provider,
        )

    app = FastAPI(title=API_TITLE, version=API_VERSION)
    app.state.dependencies = dependencies

    # Collection + run-status (task 14.1). Data-listing, enrichment, and config
    # endpoints (task 14.2). Analysis endpoints (task 14.3). AI analysis and
    # health/local-tooling endpoints (task 14.4).
    app.include_router(collection_router)
    app.include_router(data_router)
    app.include_router(analysis_router)
    app.include_router(cross_investor_router)
    app.include_router(system_router)

    # Serve the built React + Vite SPA as static assets (task 15.1). This is
    # registered AFTER the /api routers so API routes take precedence, and is
    # mounted only when frontend/dist exists - before a build (and in tests)
    # the mount is skipped so the backend behaves exactly as before
    # (Requirement 13.5: the SPA is served by, and talks only to, the local
    # API server).
    mount_spa(app)

    return app


__all__ = ["create_app", "API_TITLE", "API_VERSION"]
