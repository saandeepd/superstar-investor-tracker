"""Auto-discovery of superstar investors from Trendlyne's index pages.

Trendlyne lists superstar investors across paginated index pages:
- Individual: /portfolio/superstar-shareholders/index/
- Institutional: /portfolio/superstar-shareholders/index/institutional/
- FII: /portfolio/superstar-shareholders/index/fii/

Each page shows ~50 investors in a table. Pagination is client-side (clicking
"Next" swaps the table content without changing the URL). This module navigates
through all pages to discover every investor profile URL, which the scraper
then visits to collect holdings.

The discovered profiles are cached so subsequent collection runs don't need to
re-scrape the index unless explicitly requested.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tracker.models import SourceType, SuperstarCategory

# Index page URLs per category.
INDEX_URLS: dict[SuperstarCategory, str] = {
    SuperstarCategory.INDIVIDUAL: "https://trendlyne.com/portfolio/superstar-shareholders/index/",
    SuperstarCategory.INSTITUTIONAL: "https://trendlyne.com/portfolio/superstar-shareholders/index/institutional/",
    SuperstarCategory.FII: "https://trendlyne.com/portfolio/superstar-shareholders/index/fii/",
}

# Where the discovered investor cache is stored.
DEFAULT_CACHE_PATH = Path.home() / ".tracker-investor-cache.json"


@dataclass
class InvestorProfile:
    """A discovered superstar investor profile."""

    name: str
    url: str  # Full URL to their portfolio page
    category: str  # "INDIVIDUAL", "INSTITUTIONAL", or "FII"


@dataclass
class DiscoveryCache:
    """Cache of discovered investors, per category."""

    individual: list[InvestorProfile] = field(default_factory=list)
    institutional: list[InvestorProfile] = field(default_factory=list)
    fii: list[InvestorProfile] = field(default_factory=list)
    discovered_at: str | None = None

    def targets_for(self, source: SourceType) -> list[str]:
        """Return the profile URLs for a given source type."""
        if source is SourceType.INDIVIDUAL:
            return [p.url for p in self.individual]
        if source is SourceType.INSTITUTIONAL:
            return [p.url for p in self.institutional]
        if source is SourceType.FII:
            return [p.url for p in self.fii]
        return []

    def save(self, path: Path = DEFAULT_CACHE_PATH) -> None:
        """Persist the cache to disk."""
        data = {
            "discovered_at": self.discovered_at,
            "individual": [{"name": p.name, "url": p.url} for p in self.individual],
            "institutional": [{"name": p.name, "url": p.url} for p in self.institutional],
            "fii": [{"name": p.name, "url": p.url} for p in self.fii],
        }
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path = DEFAULT_CACHE_PATH) -> "DiscoveryCache | None":
        """Load a previously saved cache, or None if not found."""
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                individual=[InvestorProfile(name=p["name"], url=p["url"], category="INDIVIDUAL") for p in data.get("individual", [])],
                institutional=[InvestorProfile(name=p["name"], url=p["url"], category="INSTITUTIONAL") for p in data.get("institutional", [])],
                fii=[InvestorProfile(name=p["name"], url=p["url"], category="FII") for p in data.get("fii", [])],
                discovered_at=data.get("discovered_at"),
            )
        except (json.JSONDecodeError, KeyError, TypeError):
            return None


def discover_all_investors(
    *,
    profile_dir: Path | None = None,
    categories: list[SuperstarCategory] | None = None,
) -> DiscoveryCache:
    """Navigate Trendlyne's index pages and discover all investor profiles.

    Opens a headed browser (using the persistent profile for authentication),
    navigates through pagination on each category's index page, and returns
    a DiscoveryCache with all found investor profile URLs.

    This is meant to be run once (or periodically) to refresh the investor list.
    The cache is saved to disk so the server can use it as the target provider
    without re-scraping the index every time.
    """
    from playwright.sync_api import sync_playwright
    from .browser import get_profile_dir

    profile = str(profile_dir or get_profile_dir())
    categories = categories or list(SuperstarCategory)

    cache = DiscoveryCache(discovered_at=datetime.now(timezone.utc).isoformat())

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=profile,
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1280, "height": 800},
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_navigation_timeout(45000)

            for category in categories:
                index_url = INDEX_URLS[category]
                investors = _scrape_index_page(page, index_url, category)
                if category is SuperstarCategory.INDIVIDUAL:
                    cache.individual = investors
                elif category is SuperstarCategory.INSTITUTIONAL:
                    cache.institutional = investors
                elif category is SuperstarCategory.FII:
                    cache.fii = investors
                print(f"  {category.value}: {len(investors)} investors discovered")
        finally:
            context.close()

    cache.save()
    return cache


def _scrape_index_page(
    page: Any, index_url: str, category: SuperstarCategory
) -> list[InvestorProfile]:
    """Navigate through all pages of an index and collect investor profiles."""
    page.goto(index_url, wait_until="networkidle")
    page.wait_for_timeout(3000)

    all_hrefs: set[str] = set()
    investors: list[InvestorProfile] = []
    page_num = 1
    max_pages = 20  # safety limit

    while page_num <= max_pages:
        # Extract investor links from the visible table
        links = page.eval_on_selector_all(
            'table tbody tr a[href*="/latest/"]',
            "els => els.map(e => ({name: e.textContent.trim(), href: e.href}))",
        )

        new_count = 0
        for link in links:
            href = link["href"]
            name = link["name"]
            if href not in all_hrefs and name:
                all_hrefs.add(href)
                investors.append(
                    InvestorProfile(name=name, url=href, category=category.value)
                )
                new_count += 1

        # No new links found = we've seen all pages
        if new_count == 0 and page_num > 1:
            break

        # Try to click Next for the next page
        next_btn = page.locator('text="Next"').first
        if next_btn.count() > 0:
            try:
                next_btn.click()
                page.wait_for_timeout(2000)
                page_num += 1
            except Exception:
                break
        else:
            break

    return investors


def get_target_provider(cache_path: Path = DEFAULT_CACHE_PATH):
    """Build a target_provider function from the cached investor list.

    Returns a callable that the orchestrator uses to get the list of profile
    URLs to scrape for each source type. If no cache exists, returns an empty
    list (the user needs to run discovery first).
    """
    cache = DiscoveryCache.load(cache_path)

    def provider(source: SourceType) -> list[str]:
        if cache is None:
            return []
        return cache.targets_for(source)

    return provider


__all__ = [
    "InvestorProfile",
    "DiscoveryCache",
    "INDEX_URLS",
    "discover_all_investors",
    "get_target_provider",
    "DEFAULT_CACHE_PATH",
]
