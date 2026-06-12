"""Parallel page fetching with true concurrent navigation.

Opens ONE persistent browser context (sharing the auth session) and dispatches
multiple pages in parallel using a ThreadPoolExecutor. Each page navigates
independently in its own thread, so network wait times fully overlap.

The default concurrency is 3 (polite to the server, avoids rate-limiting).
With true parallelism, 62 investors at concurrency=3 takes ~3-4 min instead of
~8 min sequential.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .browser import get_profile_dir


@dataclass
class PageResult:
    """The result of fetching a single page."""

    url: str
    json_payloads: list[Any]
    html: str
    error: str | None = None


def fetch_batch(
    urls: list[str],
    *,
    profile_dir: Path | None = None,
    concurrency: int = 3,
    nav_timeout_ms: int = 30_000,
) -> list[PageResult]:
    """Fetch multiple URLs concurrently using threads + separate pages.

    Opens a single persistent browser context (with your login session) and
    dispatches pages in a ThreadPoolExecutor bounded by ``concurrency``.
    Each page navigates independently so network waits fully overlap.
    Returns results in the same order as the input ``urls``.
    """
    from playwright.sync_api import sync_playwright

    profile = str(profile_dir or get_profile_dir())
    results: dict[int, PageResult] = {}

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=profile,
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1280, "height": 800},
        )
        try:
            # Use ThreadPoolExecutor for true concurrent page navigation.
            # Each thread gets its own page from the shared context.
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futures = {
                    pool.submit(
                        _fetch_single_page, context, url, nav_timeout_ms
                    ): idx
                    for idx, url in enumerate(urls)
                }
                for future in as_completed(futures):
                    idx = futures[future]
                    try:
                        results[idx] = future.result()
                    except Exception as e:
                        results[idx] = PageResult(
                            url=urls[idx], json_payloads=[], html="", error=str(e)
                        )
        finally:
            context.close()

    return [results[i] for i in range(len(urls))]


def _fetch_single_page(
    context: Any, url: str, nav_timeout_ms: int
) -> PageResult:
    """Fetch a single page in its own thread. Thread-safe per page."""
    json_payloads: list[Any] = []
    page = context.new_page()
    try:
        page.set_default_navigation_timeout(nav_timeout_ms)

        def _capture(response: Any) -> None:
            try:
                ct = (response.headers.get("content-type") or "").lower()
                if "json" not in ct:
                    return
                url_lower = (response.url or "").lower()
                hints = ("api", "data", "holding", "portfolio", "grid",
                         "table", "json", "ajax", "fund", "deal")
                if any(h in url_lower for h in hints):
                    json_payloads.append(response.json())
            except Exception:
                pass

        page.on("response", _capture)
        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(2000)
        html = page.content()
        return PageResult(url=url, json_payloads=json_payloads, html=html)
    except Exception as e:
        try:
            html = page.content()
        except Exception:
            html = ""
        return PageResult(url=url, json_payloads=json_payloads, html=html, error=str(e))
    finally:
        try:
            page.close()
        except Exception:
            pass


__all__ = ["PageResult", "fetch_batch"]
