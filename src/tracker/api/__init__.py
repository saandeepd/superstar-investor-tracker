"""API_Server - FastAPI app bound to 127.0.0.1 serving the Web_UI and operations.

Importing from ``tracker.api`` gives the application factory
(:func:`create_app`), the dependency bundle (:class:`AppDependencies` and
:func:`build_dependencies`), and the loopback-bound server entry point
(:func:`run`).
"""

from __future__ import annotations

from .app import create_app
from .dependencies import (
    AppDependencies,
    build_dependencies,
    get_dependencies,
    get_orchestrator,
)
from .server import DEFAULT_HOST, DEFAULT_PORT, run

__all__ = [
    "create_app",
    "AppDependencies",
    "build_dependencies",
    "get_dependencies",
    "get_orchestrator",
    "run",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
]
