"""API_Server routers.

Each router groups a cohesive set of endpoints. Collection and run-status live
in :mod:`tracker.api.routers.collection`; the data-listing, enrichment, config,
analysis, AI, and health routers are added by later tasks and mounted the same
way in :func:`tracker.api.app.create_app`.
"""

from __future__ import annotations

from .analysis import router as analysis_router
from .collection import router as collection_router
from .cross_investor import router as cross_investor_router
from .data import router as data_router
from .system import router as system_router

__all__ = [
    "collection_router",
    "data_router",
    "analysis_router",
    "cross_investor_router",
    "system_router",
]
