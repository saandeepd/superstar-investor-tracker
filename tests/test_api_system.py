"""Tests for the AI-analysis and health endpoints (task 14.4).

Exercises ``POST /api/ai/analyze`` and ``GET /api/health`` through the FastAPI
TestClient with an :class:`AppDependencies` bundle wired to a temp DB. No
network or browser is used: the AI adapter is driven through an injected
``ai_provider_call`` (or a pre-built adapter), and the Playwright/browser
availability probes are monkeypatched both ways.

Covered behavior:
* AI not-configured path returns a non-configured result without raising, so
  non-AI functionality is unaffected (Requirement 12.4),
* a configured provider (via injected ``provider_call``) passes the request
  through and returns the provider result (Requirement 12.4),
* a configured provider that fails terminally returns a failed result (stored
  data unchanged) (Requirement 12.5),
* ``GET /api/health`` reports local-tooling status, naming missing tools and
  referencing their setup instruction (Requirement 15.3).
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tracker.ai import AIAnalysisRequest, AIAnalysisResult
from tracker.api import create_app
from tracker.api.dependencies import AppDependencies
from tracker.api.routers import system as system_router
from tracker.config import AIConfig, AppConfig, ConfigManager, RetryPolicy
from tracker.scheduler import CollectionScheduler
from tracker.schema import SchemaManager
from tracker.store import DataStore


class FakeScraper:
    """Minimal Scraper stub; the system endpoints never invoke it."""

    def collect_superstar_holdings(self, category, targets):
        return iter(())

    def collect_bulk_block_deals(self):
        return iter(())

    def collect_mutual_fund_holdings(self, targets):
        return iter(())


def _build_app(tmp_path, *, config=None, ai_adapter=None, ai_provider_call=None):
    """Wire an AppDependencies bundle over a temp DB; return (client, deps)."""
    config_manager = ConfigManager(tmp_path / "config.yaml")
    config_manager.update(config or AppConfig())
    store = DataStore(str(tmp_path / "tracker.db"))

    class _StubOrchestrator:
        pass

    deps = AppDependencies(
        config_manager=config_manager,
        store=store,
        schema_manager=SchemaManager(),
        scheduler=CollectionScheduler(),
        scraper=FakeScraper(),
        orchestrator=_StubOrchestrator(),
        ai_adapter=ai_adapter,
        ai_provider_call=ai_provider_call,
    )
    app = create_app(dependencies=deps)
    return TestClient(app), deps


# ---------------------------------------------------------------------------
# POST /api/ai/analyze (Requirements 12.4, 12.5)
# ---------------------------------------------------------------------------


def test_ai_analyze_not_configured_returns_result_without_raising(tmp_path):
    # Default config has no AI provider -> NullAIAdapter is wired.
    client, _ = _build_app(tmp_path)

    response = client.post(
        "/api/ai/analyze",
        json={"prompt": "Analyze TCS", "context": {"stock": "TCS"}},
    )
    # The endpoint must not error - non-AI functionality is unaffected (12.4).
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["content"] == ""
    assert body["message"] == "AI not configured"


def test_ai_analyze_configured_provider_passes_through_result(tmp_path):
    config = AppConfig(ai=AIConfig(provider="fake-provider"))
    captured: dict[str, AIAnalysisRequest] = {}

    def provider_call(request: AIAnalysisRequest) -> AIAnalysisResult:
        captured["request"] = request
        return AIAnalysisResult.success("TCS looks strong", message="done")

    client, _ = _build_app(
        tmp_path, config=config, ai_provider_call=provider_call
    )

    response = client.post(
        "/api/ai/analyze",
        json={
            "prompt": "Analyze TCS",
            "context": {"stock": "TCS"},
            "analysis_type": "recommendation",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["content"] == "TCS looks strong"
    assert body["message"] == "done"
    # The relevant stock data was passed through to the provider (12.4).
    assert captured["request"].prompt == "Analyze TCS"
    assert captured["request"].context == {"stock": "TCS"}
    assert captured["request"].analysis_type == "recommendation"


def test_ai_analyze_failing_provider_returns_failed_result(tmp_path):
    # One attempt, no wait, so the terminal failure is quick.
    config = AppConfig(
        ai=AIConfig(provider="flaky-provider"),
        retry_policy=RetryPolicy(max_attempts=1, wait_seconds=0.0),
    )

    def provider_call(request: AIAnalysisRequest) -> AIAnalysisResult:
        raise RuntimeError("provider exploded")

    client, _ = _build_app(
        tmp_path, config=config, ai_provider_call=provider_call
    )

    response = client.post("/api/ai/analyze", json={"prompt": "Analyze TCS"})
    # A failing provider must not crash the API (12.5) - it reports a result.
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["content"] == ""
    assert "flaky-provider" in body["message"]


def test_ai_analyze_uses_injected_adapter(tmp_path):
    class StubAdapter:
        def analyze(self, payload: AIAnalysisRequest) -> AIAnalysisResult:
            return AIAnalysisResult.success("stub content")

    client, _ = _build_app(tmp_path, ai_adapter=StubAdapter())
    response = client.post("/api/ai/analyze", json={"prompt": "hi"})
    assert response.status_code == 200
    assert response.json()["content"] == "stub content"


# ---------------------------------------------------------------------------
# GET /api/health (Requirement 15.3)
# ---------------------------------------------------------------------------


def test_health_reports_ok_when_tooling_present(tmp_path, monkeypatch):
    monkeypatch.setattr(
        system_router, "probe_playwright_installed", lambda: True
    )
    monkeypatch.setattr(
        system_router, "probe_browser_installed", lambda: True
    )

    client, _ = _build_app(tmp_path)
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["missing_tools"] == []
    assert body["setup_references"] == []
    checks = {c["name"]: c for c in body["checks"]}
    assert checks["playwright"]["available"] is True
    assert checks["playwright-browser"]["available"] is True


def test_health_reports_missing_tool_with_setup_reference(tmp_path, monkeypatch):
    # Playwright import check fails -> both checks unavailable, with references.
    monkeypatch.setattr(
        system_router, "probe_playwright_installed", lambda: False
    )
    monkeypatch.setattr(
        system_router, "probe_browser_installed", lambda: True
    )

    client, _ = _build_app(tmp_path)
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert "playwright" in body["missing_tools"]
    assert "playwright-browser" in body["missing_tools"]
    # A setup reference is surfaced for the missing tooling (15.3).
    assert body["setup_references"]
    assert all(ref for ref in body["setup_references"])
    checks = {c["name"]: c for c in body["checks"]}
    assert checks["playwright"]["available"] is False
    assert checks["playwright"]["setup_reference"]


def test_health_reports_missing_browser_only(tmp_path, monkeypatch):
    # Package present but browser missing -> only the browser check is missing.
    monkeypatch.setattr(
        system_router, "probe_playwright_installed", lambda: True
    )
    monkeypatch.setattr(
        system_router, "probe_browser_installed", lambda: False
    )

    client, _ = _build_app(tmp_path)
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["missing_tools"] == ["playwright-browser"]
    checks = {c["name"]: c for c in body["checks"]}
    assert checks["playwright"]["available"] is True
    assert checks["playwright-browser"]["available"] is False
    assert checks["playwright-browser"]["setup_reference"]
