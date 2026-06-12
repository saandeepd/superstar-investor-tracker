"""Serve the built React + Vite SPA (Web_UI) as static assets.

The FastAPI process serves the SPA so the Web_UI can communicate with the local
API server on the same origin (Requirement 13.5). The build output lives in
``frontend/dist`` and is produced by ``npm run build`` in ``frontend/``.

:func:`mount_spa` mounts the built assets at ``/`` with an SPA fallback to
``index.html`` for client-side routes, but **only when the ``dist`` directory
exists**. Before a build (and in the test suite) ``dist`` is absent, so nothing
is mounted and the API behaves exactly as before. The ``/api`` routers are
always included before the mount, so API routes take precedence over the
catch-all static mount.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles


def default_spa_dist_dir() -> Path:
    """Return the conventional ``frontend/dist`` directory for the SPA build.

    Resolved relative to the repository root (four levels up from this file:
    ``src/tracker/api/static.py`` -> repo root), matching the ``frontend/``
    placeholder at the project root.
    """
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "frontend" / "dist"


class SPAStaticFiles(StaticFiles):
    """``StaticFiles`` that falls back to ``index.html`` for SPA routes.

    A single-page app uses client-side routing, so a request for a path that is
    not a real file (e.g. ``/data``) should still return ``index.html`` and let
    the SPA render the right view. Real missing assets (e.g. a hashed JS bundle)
    still surface as 404s.
    """

    async def get_response(self, path: str, scope) -> Response:  # type: ignore[override]
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404:
                # Fall back to the SPA entry point for client-side routes.
                return await super().get_response("index.html", scope)
            raise


def mount_spa(app: FastAPI, dist_dir: Path | None = None) -> bool:
    """Mount the built SPA at ``/`` when the ``dist`` directory exists.

    Returns ``True`` if the SPA was mounted, ``False`` otherwise. The mount is
    skipped (returning ``False``) when ``dist`` is missing or has no
    ``index.html`` so the backend still imports and the test suite is
    unaffected. ``/api`` routes are registered before this mount and therefore
    take precedence over the catch-all static mount.
    """
    dist = dist_dir if dist_dir is not None else default_spa_dist_dir()
    if not dist.is_dir() or not (dist / "index.html").is_file():
        return False

    app.mount(
        "/",
        SPAStaticFiles(directory=str(dist), html=True),
        name="spa",
    )
    return True


__all__ = ["mount_spa", "SPAStaticFiles", "default_spa_dist_dir"]
