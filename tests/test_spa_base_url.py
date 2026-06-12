"""Smoke test for the SPA's API base URL (task 15.6).

Requirement 13.5: the Web_UI (the React + Vite SPA) must communicate ONLY with
the local API_Server. The FastAPI process serves the SPA as static assets, so
the same origin that served the SPA *is* the local API_Server (bound to
``127.0.0.1`` only - see ``tests/test_server_binding.py``).

The SPA therefore points its API client at the **same-origin relative path**
``"/api"`` rather than an absolute ``http(s)://host`` URL. A relative path can
only ever resolve against the origin that served the page, which is the local
server; it is impossible for it to address a remote host. During ``vite dev``
the dev server proxies ``/api`` to the local FastAPI on ``127.0.0.1``, so the
same guarantee holds in development.

These tests read the SPA source (no JS runtime/node_modules required) and
assert that invariant statically:

* ``API_BASE_URL`` is the relative same-origin path ``"/api"`` (not an absolute
  URL to a remote host);
* the client does not hardcode any non-loopback absolute base URL;
* the vite dev proxy target for ``/api`` points at the loopback address.

Validates: Requirements 13.5
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

# Locate the SPA sources relative to the repository root (this file lives in
# ``<repo>/tests/``), so the frontend is a sibling of ``tests``.
REPO_ROOT = Path(__file__).resolve().parent.parent
CLIENT_TS = REPO_ROOT / "frontend" / "src" / "api" / "client.ts"
VITE_CONFIG_TS = REPO_ROOT / "frontend" / "vite.config.ts"

# Matches: export const API_BASE_URL = "/api";  (single or double quotes)
API_BASE_URL_RE = re.compile(
    r"""export\s+const\s+API_BASE_URL\s*=\s*["']([^"']*)["']""",
)


def _read(path: Path) -> str:
    assert path.exists(), f"expected SPA source file to exist: {path}"
    return path.read_text(encoding="utf-8")


def _is_loopback_host(host: str) -> bool:
    """True if ``host`` is localhost or a loopback IP."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def test_client_source_exists():
    """The SPA API client source must be present to assert its base URL."""
    assert CLIENT_TS.exists(), f"missing SPA API client: {CLIENT_TS}"


def test_api_base_url_is_relative_same_origin_path():
    """``API_BASE_URL`` is the relative ``/api`` path, never an absolute URL.

    A relative path resolves against the origin that served the SPA (the local
    API_Server), so it can only ever talk to localhost.
    """
    source = _read(CLIENT_TS)
    match = API_BASE_URL_RE.search(source)
    assert match is not None, "could not find an `export const API_BASE_URL` declaration"

    base_url = match.group(1)
    assert base_url == "/api", f"expected base URL '/api', found {base_url!r}"

    # A same-origin relative path must start with '/' and carry no scheme/host.
    assert base_url.startswith("/"), "API base URL must be a root-relative path"
    parsed = urlparse(base_url)
    assert parsed.scheme == "", f"API base URL must not specify a scheme, got {parsed.scheme!r}"
    assert parsed.netloc == "", f"API base URL must not specify a host, got {parsed.netloc!r}"


def test_api_base_url_is_not_absolute_remote_url():
    """The declared base URL must not be an absolute http(s) URL to a remote host."""
    source = _read(CLIENT_TS)
    base_url = API_BASE_URL_RE.search(source).group(1)

    assert not base_url.startswith(("http://", "https://", "//")), (
        f"API base URL must be relative, not an absolute/protocol-relative URL: {base_url!r}"
    )


def test_client_does_not_hardcode_non_loopback_base_url():
    """No absolute http(s) URL to a non-loopback host appears in the client source.

    Comments in ``client.ts`` legitimately mention ``http://...`` while
    explaining the design, so we only fail on absolute URLs that point at a
    *non-loopback* host (an actual cross-origin target).
    """
    source = _read(CLIENT_TS)
    absolute_urls = re.findall(r"https?://([^/\s\"')]+)", source)

    offending = []
    for authority in absolute_urls:
        host = authority.split("@")[-1].split(":")[0]  # strip creds + port
        if not _is_loopback_host(host):
            offending.append(authority)

    assert not offending, (
        "SPA client must not reference a non-loopback absolute URL "
        f"(Requirement 13.5); found: {offending}"
    )


def test_vite_dev_proxy_targets_loopback():
    """The vite dev proxy for ``/api`` must forward to the loopback API server.

    This keeps development consistent with production: even though the dev
    server runs on its own origin, ``/api`` requests are proxied to the local
    FastAPI bound to 127.0.0.1, so the SPA still only reaches the local server.
    """
    source = _read(VITE_CONFIG_TS)

    # There must be a proxy entry for the "/api" prefix.
    assert re.search(r"""["']/api["']\s*:""", source), (
        "vite config must define a dev proxy entry for '/api'"
    )

    targets = re.findall(r"""target\s*:\s*["'](https?://[^"']+)["']""", source)
    assert targets, "vite '/api' proxy must declare a target URL"

    for target in targets:
        host = urlparse(target).hostname or ""
        assert _is_loopback_host(host), (
            f"vite dev proxy target must point at the local server, got {target!r}"
        )


if __name__ == "__main__":  # pragma: no cover - convenience for ad-hoc runs
    raise SystemExit(pytest.main([__file__, "-v"]))
