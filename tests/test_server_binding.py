"""Smoke test for loopback-only server binding (task 14.6).

The local API_Server must be reachable only from the local machine: it is a
single-user tool with no authentication, so it binds to the loopback interface
(``127.0.0.1``) and never to ``0.0.0.0`` or a LAN address. This keeps the Web_UI
communicating only with the local API_Server (Requirement 13.5).

These tests do not start a real server. They assert the documented default host
and capture the ``host`` argument that :func:`tracker.api.server.run` passes to
``uvicorn.run`` by monkeypatching both ``uvicorn.run`` (so nothing actually
listens) and ``create_app`` (so no real DB/deps are constructed).

Validates: Requirements 13.5
"""

from __future__ import annotations

import ipaddress

from tracker.api import server


def test_default_host_is_loopback():
    """The documented default host is the IPv4 loopback address, not a wildcard/LAN bind."""
    assert server.DEFAULT_HOST == "127.0.0.1"
    # And it is genuinely a loopback address, never the 0.0.0.0 wildcard.
    assert ipaddress.ip_address(server.DEFAULT_HOST).is_loopback
    assert server.DEFAULT_HOST != "0.0.0.0"


def test_run_binds_uvicorn_to_loopback_by_default(monkeypatch):
    """``run()`` invokes ``uvicorn.run`` with ``host="127.0.0.1"`` by default."""
    captured: dict[str, object] = {}

    # Avoid building a real app (no DB/deps needed for a binding smoke test).
    sentinel_app = object()
    monkeypatch.setattr(server, "create_app", lambda **kwargs: sentinel_app)

    # Capture the uvicorn.run call instead of actually serving.
    import uvicorn

    def fake_uvicorn_run(app, *, host, port, **kwargs):
        captured["app"] = app
        captured["host"] = host
        captured["port"] = port

    monkeypatch.setattr(uvicorn, "run", fake_uvicorn_run)

    server.run()

    assert captured["app"] is sentinel_app
    # The default bind must be loopback only - not the wildcard or a LAN address.
    assert captured["host"] == "127.0.0.1"
    assert ipaddress.ip_address(captured["host"]).is_loopback
    assert captured["host"] != "0.0.0.0"
    assert captured["port"] == server.DEFAULT_PORT


def test_run_default_host_is_not_wildcard_or_lan(monkeypatch):
    """Regression guard: the captured default host is never a network-exposed bind."""
    captured: dict[str, object] = {}

    monkeypatch.setattr(server, "create_app", lambda **kwargs: object())

    import uvicorn

    monkeypatch.setattr(
        uvicorn,
        "run",
        lambda app, *, host, port, **kwargs: captured.update(host=host),
    )

    server.run()

    host = captured["host"]
    parsed = ipaddress.ip_address(host)
    assert parsed.is_loopback
    # Explicitly reject the common network-exposed binds.
    assert not parsed.is_unspecified  # rules out 0.0.0.0
    assert not parsed.is_private or parsed.is_loopback  # no LAN (e.g. 192.168.x.x)
