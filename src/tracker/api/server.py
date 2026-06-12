"""Uvicorn entry point for the local API_Server.

The server binds to the loopback interface (``127.0.0.1``) by default so the
tool is never network-exposed: it is a single-user local application with no
authentication, and loopback-only binding is what keeps it safe (Requirement
13.5; the binding is asserted by task 14.6). Callers may override ``host`` only
deliberately - LAN exposure would require adding authentication first.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

from .app import create_app

# Loopback only. Do not change this default; see the module docstring and the
# design note on local-only binding (Requirement 13.5).
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_DB_PATH = "tracker.db"


def run(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: str | Path = DEFAULT_DB_PATH,
    config_path: str | Path | None = None,
) -> None:
    """Build the app and serve it with uvicorn bound to ``host``:``port``.

    ``host`` defaults to ``127.0.0.1`` so the server is reachable only from the
    local machine. The database and config files are wired through
    :func:`tracker.api.app.create_app`.
    """
    import uvicorn

    app = create_app(db_path=db_path, config_path=config_path)
    uvicorn.run(app, host=host, port=port)


def build_default_app(
    *, db_path: str | Path = DEFAULT_DB_PATH, config_path: str | Path | None = None
) -> FastAPI:
    """Construct the production app without starting the server (used by tooling)."""
    return create_app(db_path=db_path, config_path=config_path)


__all__ = ["run", "build_default_app", "DEFAULT_HOST", "DEFAULT_PORT", "DEFAULT_DB_PATH"]
