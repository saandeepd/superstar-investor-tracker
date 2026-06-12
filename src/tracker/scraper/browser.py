"""Persistent browser context for authenticated Trendlyne scraping.

Trendlyne blocks headless browsers via WAF/CDN (403). The workaround is a
**persistent browser profile**: Playwright's ``launch_persistent_context``
stores cookies, localStorage, and session data in a ``user_data_dir`` on disk.
The user logs in once (in headed mode via :func:`login_interactive`), and all
subsequent headless scraping runs reuse that authenticated session.

Usage workflow:
    1. Run ``python -m tracker login`` (or call :func:`login_interactive`) —
       opens a visible Chromium window on Trendlyne's login page. Log in
       normally, then close the browser.
    2. Run the server / trigger collection as usual — the scraper automatically
       uses the stored session cookies from the profile directory.

The profile directory defaults to ``~/.tracker-browser-profile/`` and is
configurable via the ``TRACKER_BROWSER_PROFILE`` environment variable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

DEFAULT_PROFILE_DIR = Path.home() / ".tracker-browser-profile"
PROFILE_ENV_VAR = "TRACKER_BROWSER_PROFILE"

# Trendlyne homepage — the user can navigate to login from here.
LOGIN_URL = "https://trendlyne.com/"


def get_profile_dir() -> Path:
    """Return the browser profile directory (from env or default)."""
    env = os.environ.get(PROFILE_ENV_VAR)
    if env:
        return Path(env)
    return DEFAULT_PROFILE_DIR


def profile_exists() -> bool:
    """Return whether the persistent profile directory has been initialized."""
    profile = get_profile_dir()
    # A valid Chromium profile has at least a Default/ or cookies file.
    return profile.is_dir() and any(profile.iterdir())


def login_interactive(
    url: str = LOGIN_URL,
    *,
    profile_dir: Path | None = None,
    timeout_ms: int = 0,
) -> None:
    """Open a headed browser for the user to log in to Trendlyne.

    The browser uses a persistent context (``user_data_dir``) so that cookies
    and session state are saved to disk. After the user logs in and closes the
    browser (or the optional timeout elapses), subsequent headless runs reuse
    the stored session.

    Parameters
    ----------
    url:
        The page to navigate to (defaults to the Trendlyne login page).
    profile_dir:
        Where to store the browser profile; defaults to :func:`get_profile_dir`.
    timeout_ms:
        If > 0, the browser auto-closes after this many ms. If 0 (default),
        it stays open until the user closes it manually.
    """
    from playwright.sync_api import sync_playwright

    profile = str(profile_dir or get_profile_dir())
    print(f"Opening browser with persistent profile at: {profile}")
    print(f"Navigating to: {url}")
    print("Log in to Trendlyne, then close the browser window when done.")

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=profile,
            headless=False,
            # Use a realistic viewport and user agent so Trendlyne doesn't
            # flag the session as suspicious.
            viewport={"width": 1280, "height": 800},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(url, wait_until="domcontentloaded")

        if timeout_ms > 0:
            page.wait_for_timeout(timeout_ms)
        else:
            # Wait until the user closes the browser window.
            try:
                context.pages[0].wait_for_event("close", timeout=0)
            except Exception:
                pass

        context.close()

    print("Browser closed. Session saved.")
    print("You can now run collection — the scraper will reuse your login session.")


def fetch_with_persistent_context(
    url: str,
    *,
    profile_dir: Path | None = None,
    nav_timeout_ms: int = 30_000,
    headless: bool = False,
) -> tuple[list[Any], str]:
    """Navigate to ``url`` using the persistent browser profile.

    Returns ``(json_payloads, html)`` — the intercepted JSON responses and the
    rendered page HTML, exactly what the scraper's hybrid strategy needs.

    Uses ``launch_persistent_context`` so the stored cookies/session from a
    prior :func:`login_interactive` call are automatically sent with every
    request, bypassing the WAF that blocks anonymous headless browsers.

    NOTE: ``headless=False`` (headed mode) is the default because Trendlyne's
    WAF blocks headless Chromium. The browser window opens during collection
    and closes automatically when done.
    """
    from playwright.sync_api import sync_playwright

    profile = str(profile_dir or get_profile_dir())
    json_payloads: list[Any] = []

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=profile,
            headless=headless,
            viewport={"width": 1280, "height": 800},
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_navigation_timeout(nav_timeout_ms)

            def _capture(response: Any) -> None:
                try:
                    ct = (response.headers.get("content-type") or "").lower()
                    if "json" not in ct:
                        return
                    url_lower = (response.url or "").lower()
                    hints = ("api", "data", "holding", "portfolio", "grid",
                             "table", "json", "ajax", "fund", "deal", "bulk")
                    if any(h in url_lower for h in hints):
                        json_payloads.append(response.json())
                except Exception:
                    pass

            page.on("response", _capture)
            page.goto(url, wait_until="networkidle")
            # Give JS-rendered tables a moment to settle.
            page.wait_for_timeout(3000)
            html = page.content()
        finally:
            context.close()

    return json_payloads, html


__all__ = [
    "get_profile_dir",
    "profile_exists",
    "login_interactive",
    "fetch_with_persistent_context",
    "DEFAULT_PROFILE_DIR",
    "PROFILE_ENV_VAR",
    "LOGIN_URL",
]
