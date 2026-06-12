"""AI-analysis and health endpoints (Requirements 12.4, 12.5, 15.3).

* ``POST /api/ai/analyze`` runs an AI analysis through the configured
  :class:`~tracker.ai.AIAdapter`. It is guarded by the configured provider: when
  none is configured the wired adapter is a
  :class:`~tracker.ai.NullAIAdapter`, so the endpoint returns a non-configured
  result (``ok=False``, "AI not configured") without raising, leaving all
  non-AI functionality unaffected (Requirement 12.4). When a provider is
  configured but its call fails terminally, the adapter returns a failed result
  and stored data is left unchanged (Requirement 12.5). Either way the endpoint
  responds with HTTP 200 carrying the serialized result - AI problems never
  surface as API errors.
* ``GET /api/health`` reports whether the *local tooling* required for advanced
  collection is available - specifically Playwright and its browser - and, when
  a tool is missing, names it and references the corresponding setup
  instruction (Requirement 15.3).

The AI_Adapter is resolved through :func:`get_ai_adapter` so a test can inject a
fake adapter (or a ``provider_call``) without any network. The Playwright/browser
probes are small module-level functions (:func:`probe_playwright_installed`,
:func:`probe_browser_installed`) so tests can mock the import/availability check
both ways without touching a real browser.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends

from tracker.ai import AIAdapter, AIAnalysisRequest

from ..dependencies import get_ai_adapter
from ..schemas import AIAnalyzeRequest, serialize_ai_result

router = APIRouter(prefix="/api", tags=["system"])


# --- AI analysis (Requirements 12.4, 12.5) --------------------------------


@router.post("/ai/analyze")
def ai_analyze(
    body: AIAnalyzeRequest,
    adapter: AIAdapter = Depends(get_ai_adapter),
) -> dict[str, Any]:
    """Run an AI analysis through the configured adapter (Req 12.4, 12.5).

    Translates the request body into an :class:`~tracker.ai.AIAnalysisRequest`,
    delegates to the wired :class:`~tracker.ai.AIAdapter`, and serializes the
    result. The adapter is guaranteed not to raise into this flow: a missing
    provider yields a "AI not configured" result and a failing provider yields a
    failure result, so this endpoint always returns HTTP 200 with the result.
    """
    request = AIAnalysisRequest(
        prompt=body.prompt,
        context=body.context,
        analysis_type=body.analysis_type,
    )
    result = adapter.analyze(request)
    return serialize_ai_result(result)


# --- Health / local-tooling probe (Requirement 15.3) ----------------------

#: The required Playwright Python package.
PLAYWRIGHT_PACKAGE = "playwright"

#: Setup instruction referenced when a required local tool is missing. Points
#: the user at the "Installing local tooling for advanced collection" section of
#: the setup/run instructions (authored under task 16.1).
PLAYWRIGHT_SETUP_REFERENCE = (
    "Install Playwright with 'pip install playwright' and the browser with "
    "'python -m playwright install chromium'. See the 'Installing local "
    "tooling for advanced collection' section of the setup instructions "
    "(README)."
)


@dataclass
class ToolCheck:
    """The availability of one required local tool and how to install it.

    ``available`` is whether the tool is present; ``message`` describes the
    status; ``setup_reference`` points at the install instructions and is only
    populated when the tool is missing (Requirement 15.3).
    """

    name: str
    available: bool
    message: str
    setup_reference: str | None = None


def probe_playwright_installed() -> bool:
    """Return whether the Playwright Python package can be imported.

    Isolated as a tiny function so tests can mock the import check both ways
    without installing/uninstalling anything.
    """
    try:
        importlib.import_module(PLAYWRIGHT_PACKAGE)
        return True
    except ImportError:
        return False


def probe_browser_installed() -> bool:
    """Return whether a Playwright browser binary is installed.

    Resolves the Chromium executable path through Playwright without launching a
    browser, and reports whether that binary exists on disk. Any failure (driver
    missing, browser not installed) is treated as "not available". Isolated so
    tests can mock both the available and missing cases.
    """
    import os

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as playwright:
            executable = playwright.chromium.executable_path
        return bool(executable) and os.path.exists(executable)
    except Exception:
        return False


def _check_local_tooling() -> list[ToolCheck]:
    """Build the local-tooling checks (Playwright package + browser).

    The browser check is only meaningful when the package is importable, so a
    missing package short-circuits the browser check to "unavailable" with the
    same setup reference (Requirement 15.3).
    """
    playwright_ok = probe_playwright_installed()
    if playwright_ok:
        playwright_check = ToolCheck(
            name="playwright",
            available=True,
            message="Playwright is installed.",
        )
    else:
        playwright_check = ToolCheck(
            name="playwright",
            available=False,
            message="Playwright is not installed.",
            setup_reference=PLAYWRIGHT_SETUP_REFERENCE,
        )

    if playwright_ok and probe_browser_installed():
        browser_check = ToolCheck(
            name="playwright-browser",
            available=True,
            message="A Playwright browser is installed.",
        )
    else:
        browser_check = ToolCheck(
            name="playwright-browser",
            available=False,
            message="No Playwright browser is installed.",
            setup_reference=PLAYWRIGHT_SETUP_REFERENCE,
        )

    return [playwright_check, browser_check]


def _serialize_tool_check(check: ToolCheck) -> dict[str, Any]:
    """Serialize a :class:`ToolCheck` to JSON."""
    return {
        "name": check.name,
        "available": check.available,
        "message": check.message,
        "setup_reference": check.setup_reference,
    }


@router.get("/health")
def health() -> dict[str, Any]:
    """Report service health and required local-tooling status (Req 15.3).

    Probes the local tooling needed for advanced collection (Playwright + a
    browser). When everything is present the overall status is ``"ok"``;
    otherwise it is ``"degraded"`` and the missing tools are listed by name,
    each carrying a reference to its setup instruction so the user knows how to
    install it (Requirement 15.3). The service itself stays up regardless - the
    report is informational.
    """
    checks = _check_local_tooling()
    missing = [c for c in checks if not c.available]
    return {
        "status": "ok" if not missing else "degraded",
        "checks": [_serialize_tool_check(c) for c in checks],
        "missing_tools": [c.name for c in missing],
        "setup_references": sorted(
            {c.setup_reference for c in missing if c.setup_reference is not None}
        ),
    }


__all__ = [
    "router",
    "ToolCheck",
    "probe_playwright_installed",
    "probe_browser_installed",
    "PLAYWRIGHT_SETUP_REFERENCE",
]
