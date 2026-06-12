"""Playwright-backed Trendlyne scraper (hybrid XHR + DOM strategy).

:class:`TrendlyneScraper` implements the :class:`~tracker.scraper.base.Scraper`
protocol. For superstar holdings it drives a headless browser to a superstar's
profile, **intercepts the JSON/XHR responses** that hydrate the holdings grid,
and **falls back to DOM table extraction** when no usable JSON payload is seen
(Requirements 1.1-1.4). Each target superstar is run through the configurable
:class:`~tracker.retry.RetryHandler` so transient navigation failures are
re-attempted; a target that exhausts the policy is skipped (the orchestrator is
responsible for recording the per-target collection error and continuing).

The Playwright import is **lazy and guarded**: it is only imported when a live
fetch actually runs, so the module (and all the pure parsing logic it builds
on) imports and tests cleanly without a browser installed. Fetching is also
injectable via the ``fetcher`` constructor argument, which both keeps the live
browser code isolated and lets offline fixture tests exercise the hybrid
selection logic without a network.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterator
from urllib.parse import quote

from tracker.models import RawRecord, SourceType, SuperstarCategory
from tracker.retry import RetryHandler

from .parsing import (
    canonical_column_name,
    column_maps_from_html,
    column_maps_from_json,
    records_from_html,
    records_from_json,
    resolve_column_value,
)

DEFAULT_BASE_URL = "https://trendlyne.com"

# The real Trendlyne superstar profile URL pattern:
# https://trendlyne.com/portfolio/superstar-shareholders/{ID}/latest/{slug}-portfolio/
# The superstar listing page (to discover available investors):
_SUPERSTAR_INDEX_PATH = "/portfolio/superstar-shareholders/index/"

# Path to the consolidated bulk/block deals page. ``collect_bulk_block_deals``
# is a single-source collection (no per-target loop), so one path suffices.
_DEALS_PATH = "/equity/bulk-block-deals/"

# Path template for a single mutual fund's holdings page. ``{target}`` is the
# configured fund/plan identifier and is URL-encoded before substitution.
# Overridable via ``mutual_fund_url_builder``.
_MUTUAL_FUND_PATH = "/mutual-fund/holdings/{target}/"

# Per-category path templates for a superstar profile holdings page. ``{target}``
# is the full URL path (e.g. "/portfolio/superstar-shareholders/53781/latest/...")
# or just the numeric ID + slug. The target format expected by the scraper is
# the FULL relative URL path as seen on Trendlyne's superstar index page.
# Example targets (configured in Settings > Superstar subset):
#   /portfolio/superstar-shareholders/53781/latest/rakesh-jhunjhunwala-and-associates-portfolio/
#   /portfolio/superstar-shareholders/178317/latest/radhakishan-damani-portfolio/
_PROFILE_PATHS: dict[SuperstarCategory, str] = {
    SuperstarCategory.INDIVIDUAL: "/portfolio/superstar-shareholders/index/individual/",
    SuperstarCategory.INSTITUTIONAL: "/portfolio/superstar-shareholders/index/institutional/",
    SuperstarCategory.FII: "/portfolio/superstar-shareholders/index/fii/",
}

# Heuristics for deciding which intercepted responses are data payloads worth
# parsing as a grid, rather than tracking/analytics/asset requests.
_JSON_URL_HINTS = (
    "api",
    "data",
    "holding",
    "portfolio",
    "grid",
    "table",
    "json",
    "ajax",
)

# Ordered candidate column names for the transacting entity on a bulk/block
# deal row, mirroring the Schema_Manager's deal-entity aliases so the scraper
# can populate ``RawRecord.entity`` from the row itself (Requirement 2.2). The
# first alias present in a row supplies the entity.
_DEAL_ENTITY_ALIASES = (
    "client name",
    "client",
    "acquirer",
    "acquirer / seller",
    "acquirer/seller",
    "buyer / seller",
    "investor",
    "entity",
    "name",
    "party",
)

# Ordered candidate column names for the stock identifier on a deal row, used to
# key each deal to its shareholding-overview entry (Requirement 2.3).
_DEAL_STOCK_ALIASES = (
    "stock_id",
    "stock",
    "company",
    "company name",
    "stock name",
    "symbol",
    "ticker",
    "scrip",
    "scrip name",
    "security",
    "security name",
    "nse code",
    "bse code",
    "nse symbol",
    "isin",
)


@dataclass
class ScrapeResult:
    """Raw material captured for a single target before parsing.

    ``json_payloads`` are the parsed bodies of intercepted JSON/XHR responses
    (most-likely-grid first is not assumed; each is tried in order). ``html`` is
    the rendered DOM used for the fallback path. Either may be empty.
    """

    json_payloads: list[Any] = field(default_factory=list)
    html: str | None = None


# A fetcher takes (category, target) and returns the raw ScrapeResult. The live
# implementation uses Playwright; tests/orchestration may inject a fake.
Fetcher = Callable[[SuperstarCategory, str], ScrapeResult]


@dataclass
class DealsScrapeResult:
    """Raw material captured for the bulk/block deals source before parsing.

    ``json_payloads`` and ``html`` mirror :class:`ScrapeResult` and feed the same
    hybrid (JSON-preferred, DOM-fallback) extraction. ``shareholding_overview``
    optionally carries per-stock shareholding-overview data scraped from the same
    page, keyed by the stock identifier as it appears in the deals grid; it is
    associated with each deal whose stock matches (Requirement 2.3). Keys are
    matched tolerantly (case/spacing/punctuation-insensitive); values are
    arbitrary JSON-serializable structures persisted on the deal record.
    """

    json_payloads: list[Any] = field(default_factory=list)
    html: str | None = None
    shareholding_overview: dict[str, Any] = field(default_factory=dict)


# A deals fetcher takes no arguments (single source) and returns the raw
# DealsScrapeResult. The live implementation uses Playwright; tests/orchestration
# may inject a fake to run offline.
DealsFetcher = Callable[[], DealsScrapeResult]


# A mutual-fund fetcher takes a single fund/plan target and returns the raw
# ScrapeResult for that fund (the same raw shape as a superstar fetch). The live
# implementation uses Playwright; tests/orchestration may inject a fake.
MutualFundFetcher = Callable[[str], ScrapeResult]


class TrendlyneScraper:
    """Collects superstar holdings from Trendlyne via a hybrid strategy.

    Parameters
    ----------
    retry_handler:
        Runs each per-target fetch under the configured Retry_Policy.
    fetcher:
        Optional override for how a target's raw material is obtained. Defaults
        to the lazy Playwright-backed fetch. Supplying a fetcher avoids any
        browser/network dependency (used by offline fixture tests).
    deals_fetcher:
        Optional override for how the bulk/block deals page's raw material is
        obtained. Defaults to the lazy Playwright-backed deals fetch.
    mutual_fund_fetcher:
        Optional override for how a mutual fund's raw material is obtained.
        Defaults to the lazy Playwright-backed mutual-fund fetch. Supplying a
        fetcher avoids any browser/network dependency (used by offline tests).
    base_url:
        Root of the source site; combined with the per-category path template.
    profile_url_builder:
        Optional override for building a target's profile URL.
    deals_url_builder:
        Optional override for building the bulk/block deals page URL.
    mutual_fund_url_builder:
        Optional override for building a mutual fund's holdings URL.
    """

    def __init__(
        self,
        retry_handler: RetryHandler,
        *,
        fetcher: Fetcher | None = None,
        deals_fetcher: DealsFetcher | None = None,
        mutual_fund_fetcher: MutualFundFetcher | None = None,
        base_url: str = DEFAULT_BASE_URL,
        profile_url_builder: Callable[[SuperstarCategory, str], str] | None = None,
        deals_url_builder: Callable[[], str] | None = None,
        mutual_fund_url_builder: Callable[[str], str] | None = None,
        nav_timeout_ms: int = 30_000,
    ) -> None:
        self._retry = retry_handler
        self._fetcher = fetcher
        self._deals_fetcher = deals_fetcher
        self._mutual_fund_fetcher = mutual_fund_fetcher
        self._base_url = base_url.rstrip("/")
        self._profile_url_builder = profile_url_builder
        self._deals_url_builder = deals_url_builder
        self._mutual_fund_url_builder = mutual_fund_url_builder
        self._nav_timeout_ms = nav_timeout_ms

    # -- Scraper protocol ----------------------------------------------------

    @staticmethod
    def _entity_from_target(target: str) -> str:
        """Extract a human-friendly investor name from a target URL/slug.

        Targets are full URL paths like:
          /portfolio/superstar-shareholders/53781/latest/rakesh-jhunjhunwala-and-associates-portfolio/
        We extract "Rakesh Jhunjhunwala And Associates" from the slug portion.
        """
        import re as _re
        # Extract the slug from the URL path
        match = _re.search(r"/latest/(.+?)-portfolio/?$", target)
        if match:
            slug = match.group(1)
            # Convert slug to title case: "rakesh-jhunjhunwala-and-associates" -> "Rakesh Jhunjhunwala And Associates"
            return slug.replace("-", " ").title()
        # Fallback: strip slashes, use last path segment
        parts = [p for p in target.strip("/").split("/") if p]
        if parts:
            return parts[-1].replace("-", " ").title()
        return target

    def collect_superstar_holdings(
        self, category: SuperstarCategory, targets: list[str]
    ) -> Iterator[RawRecord]:
        """Yield one :class:`RawRecord` per stock for each target superstar.

        Uses parallel tab fetching when using the persistent browser profile
        (3 concurrent tabs by default) for ~3x speedup over sequential. Falls
        back to sequential when using an injected fetcher (tests).
        """
        if self._fetcher:
            # Injected fetcher (tests): sequential
            yield from self._collect_sequential(category, targets)
            return

        # Production: use parallel batch fetching
        yield from self._collect_parallel(category, targets)

    def _collect_sequential(
        self, category: SuperstarCategory, targets: list[str]
    ) -> Iterator[RawRecord]:
        """Sequential collection using the injected fetcher (test path)."""
        fetch = self._fetcher or self._playwright_fetch
        for target in targets:
            result = self._retry.run(
                lambda t=target: fetch(category, t),
                op_name=f"collect_superstar_holdings[{category.value}:{target}]",
            )
            if not result.is_success or result.value is None:
                continue
            entity = self._entity_from_target(target)
            yield from self._records_from_scrape(
                category.source_type, entity, result.value
            )

    def _collect_parallel(
        self, category: SuperstarCategory, targets: list[str]
    ) -> Iterator[RawRecord]:
        """Parallel collection using multiple browser tabs (production path).

        Opens ONE browser context and fetches pages 3 at a time using parallel
        tabs, yielding records as each batch completes. ~3x faster than
        sequential for large target lists.
        """
        from .parallel import fetch_batch, PageResult

        if not targets:
            return

        # Build URLs for all targets
        urls = [self.profile_url(category, t) for t in targets]

        # Fetch all pages in parallel batches (3 concurrent tabs)
        page_results = fetch_batch(
            urls,
            concurrency=3,
            nav_timeout_ms=self._nav_timeout_ms,
        )

        # Process results
        for target, result in zip(targets, page_results):
            if result.error and not result.html:
                # Total failure for this target — skip (orchestrator records error)
                continue
            entity = self._entity_from_target(target)
            scrape = ScrapeResult(
                json_payloads=result.json_payloads, html=result.html
            )
            yield from self._records_from_scrape(
                category.source_type, entity, scrape
            )

    def collect_bulk_block_deals(self) -> Iterator[RawRecord]:
        """Yield one :class:`RawRecord` per reported bulk/block deal.

        The single deals source is fetched under the Retry_Handler, then parsed
        with the same hybrid strategy as holdings (intercepted JSON preferred,
        rendered DOM as fallback). Each deal row becomes one ``RawRecord`` tagged
        ``SourceType.BULK_BLOCK`` whose ``entity`` is the transacting entity
        resolved from the row and whose ``columns`` preserve every original
        source-column name (Requirements 2.1, 2.2).

        Where shareholding-overview data is present for a deal's stock, it is
        associated with that deal by storing it in the record's ``columns`` under
        the ``"shareholding_overview"`` key, which the Data_Store persists into
        the ``BULK_DEALS.shareholding_overview`` column (Requirement 2.3).

        On a terminal fetch failure the run yields nothing rather than raising,
        so the orchestrator can record the error and continue.
        """
        fetch = self._deals_fetcher or self._playwright_fetch_deals
        result = self._retry.run(fetch, op_name="collect_bulk_block_deals")
        if not result.is_success or result.value is None:
            return
        yield from self._deal_records_from_scrape(result.value)

    def collect_mutual_fund_holdings(
        self, targets: list[str]
    ) -> Iterator[RawRecord]:
        """Yield one :class:`RawRecord` per holding change for each fund target.

        Mirrors :meth:`collect_superstar_holdings`: each configured mutual fund
        (the category/plan selection resolves to a list of fund targets) is
        fetched under the Retry_Handler and parsed with the same hybrid strategy
        (intercepted JSON preferred, rendered DOM as fallback). Each holding
        change becomes one ``RawRecord`` tagged ``SourceType.MUTUAL_FUND`` whose
        ``entity`` is the fund name and whose ``columns`` preserve every original
        source-column name (stock identifier, holding-change, reporting period),
        so the Schema_Manager can normalize them faithfully (Requirements 3.1,
        3.2).

        Per-target failures are isolated: on a terminal failure the fund is
        skipped (yields nothing) and the run continues with the remaining funds;
        recording the collection error is the orchestrator's responsibility.
        """
        fetch = self._mutual_fund_fetcher or self._playwright_fetch_mutual_fund
        for target in targets:
            result = self._retry.run(
                lambda t=target: fetch(t),
                op_name=f"collect_mutual_fund_holdings[{target}]",
            )
            if not result.is_success or result.value is None:
                # Terminal failure for this fund: isolate and move on.
                continue
            yield from self._records_from_scrape(
                SourceType.MUTUAL_FUND, target, result.value
            )

    # -- Hybrid extraction (pure given a ScrapeResult) -----------------------

    def _records_from_scrape(
        self, source: SourceType, entity: str, scrape: ScrapeResult
    ) -> list[RawRecord]:
        """Apply the hybrid strategy: prefer JSON payloads, fall back to DOM.

        The intercepted JSON payloads are tried in order; the first that yields
        any rows wins. If none produce rows, the rendered HTML is parsed for the
        holdings table.

        For superstar holdings from Trendlyne, the table headers contain the
        reporting period (e.g. "Mar 2026 Holding %"). We extract this and inject
        a synthetic "Quarter" column into each record so the Schema_Manager can
        normalize the reporting period.
        """
        scraped_at = datetime.now(timezone.utc)
        for payload in scrape.json_payloads:
            records = records_from_json(
                payload, source=source, entity=entity, scraped_at=scraped_at
            )
            if records:
                return self._inject_reporting_period(records)
        if scrape.html:
            records = records_from_html(
                scrape.html, source=source, entity=entity, scraped_at=scraped_at
            )
            return self._inject_reporting_period(records)
        return []

    @staticmethod
    def _inject_reporting_period(records: list[RawRecord]) -> list[RawRecord]:
        """Extract reporting period from Trendlyne column headers and inject it.

        Trendlyne's holdings table has headers like "Mar 2026 Holding %" or
        "Mar 2026 Change %". We detect the most recent quarter from these
        headers and add a synthetic "Quarter" column to each record so the
        Schema_Manager can normalize the reporting_period field.
        """
        import re as _re

        if not records:
            return records

        # Look at the columns of the first record for a period-like header
        first_columns = records[0].columns
        period = None
        for col_name in first_columns.keys():
            # Match patterns like "Mar 2026 Holding %" or "Mar 2026 Change %"
            match = _re.match(
                r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{4})\s",
                col_name,
            )
            if match:
                period = f"{match.group(1)} {match.group(2)}"
                break

        if period is None:
            return records

        # Inject the period as a "Quarter" column (the Schema_Manager
        # recognizes this alias and canonicalizes "Mar 2026" -> "2026-03")
        for record in records:
            if "Quarter" not in record.columns:
                record.columns["Quarter"] = period

        return records

    def _deal_column_maps(
        self, scrape: DealsScrapeResult
    ) -> list["OrderedDict[str, str | None]"]:
        """Apply the hybrid strategy to the deals source: JSON first, DOM second.

        The intercepted JSON payloads are tried in order; the first that yields
        any rows wins. If none produce rows, the rendered HTML deals table is
        parsed. Returns one ordered column map per deal row.
        """
        for payload in scrape.json_payloads:
            column_maps = column_maps_from_json(payload)
            if column_maps:
                return column_maps
        if scrape.html:
            return column_maps_from_html(scrape.html)
        return []

    def _deal_records_from_scrape(
        self, scrape: DealsScrapeResult
    ) -> list[RawRecord]:
        """Build one :class:`RawRecord` per deal row, attaching overview data.

        For each parsed deal row the transacting entity is resolved from the row
        (Requirement 2.2) and, when the deal's stock has a matching
        shareholding-overview entry, that data is stored under the
        ``"shareholding_overview"`` key so it travels with the record into the
        Data_Store (Requirement 2.3). Original source-column names and values are
        preserved unchanged.
        """
        scraped_at = datetime.now(timezone.utc)
        overview_by_key = {
            canonical_column_name(str(key)): value
            for key, value in (scrape.shareholding_overview or {}).items()
        }

        records: list[RawRecord] = []
        for columns in self._deal_column_maps(scrape):
            if not columns:
                continue
            entity = resolve_column_value(columns, _DEAL_ENTITY_ALIASES) or ""
            record_columns: "OrderedDict[str, Any]" = OrderedDict(columns)

            if overview_by_key:
                stock_value = resolve_column_value(columns, _DEAL_STOCK_ALIASES)
                if stock_value is not None:
                    overview = overview_by_key.get(canonical_column_name(stock_value))
                    if overview is not None:
                        # Synthetic column carrying the associated overview; the
                        # Data_Store reads extra_columns["shareholding_overview"]
                        # into the BULK_DEALS.shareholding_overview JSON column.
                        record_columns["shareholding_overview"] = overview

            records.append(
                RawRecord(
                    source=SourceType.BULK_BLOCK,
                    entity=entity,
                    columns=record_columns,
                    scraped_at=scraped_at,
                )
            )
        return records

    # -- Live fetch (lazy Playwright) ----------------------------------------

    def profile_url(self, category: SuperstarCategory, target: str) -> str:
        """Build the profile URL for ``target`` in ``category``.

        ``target`` can be:
        - A full relative URL path (starts with /), e.g.
          "/portfolio/superstar-shareholders/53781/latest/rakesh-jhunjhunwala-and-associates-portfolio/"
        - A full absolute URL (starts with http)
        - A legacy slug (for backwards compat with tests)
        """
        if self._profile_url_builder is not None:
            return self._profile_url_builder(category, target)
        # Full URL already
        if target.startswith("http"):
            return target
        # Full relative path (from the index page)
        if target.startswith("/"):
            return f"{self._base_url}{target}"
        # Legacy: treat as a slug in the old format (for test compat)
        path = f"/portfolio/superstar-shareholders/index/{quote(target, safe='')}/"
        return f"{self._base_url}{path}"

    def deals_url(self) -> str:
        """Build the bulk/block deals page URL."""
        if self._deals_url_builder is not None:
            return self._deals_url_builder()
        return f"{self._base_url}{_DEALS_PATH}"

    def mutual_fund_url(self, target: str) -> str:
        """Build the holdings URL for a mutual fund ``target``."""
        if self._mutual_fund_url_builder is not None:
            return self._mutual_fund_url_builder(target)
        path = _MUTUAL_FUND_PATH.format(target=quote(target, safe=""))
        return f"{self._base_url}{path}"

    def _playwright_fetch(
        self, category: SuperstarCategory, target: str
    ) -> ScrapeResult:
        """Fetch a target's raw material with a persistent browser context.

        Uses a persistent Playwright profile (stored on disk) so that an
        authenticated session established via ``python -m tracker login`` is
        reused. This bypasses WAF/CDN blocks that reject anonymous headless
        browsers. Falls back to a plain headless launch if no profile exists.
        """
        from .browser import fetch_with_persistent_context, profile_exists

        url = self.profile_url(category, target)

        if profile_exists():
            json_payloads, html = fetch_with_persistent_context(
                url, nav_timeout_ms=self._nav_timeout_ms
            )
            return ScrapeResult(json_payloads=json_payloads, html=html)

        # Fallback: no persistent profile — try a plain headless launch.
        # This will likely fail on WAF-protected sites but works for
        # unprotected pages or during testing.
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "Playwright is required for live scraping but is not installed. "
                "See the setup instructions for installing Playwright and its "
                "browser."
            ) from exc

        json_payloads_plain: list[Any] = []

        with sync_playwright() as playwright:  # pragma: no cover
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_default_navigation_timeout(self._nav_timeout_ms)

                def _capture(response: Any) -> None:
                    if not self._looks_like_json_grid(response):
                        return
                    try:
                        json_payloads_plain.append(response.json())
                    except Exception:
                        return

                page.on("response", _capture)
                page.goto(url, wait_until="networkidle")
                html_plain = page.content()
            finally:
                browser.close()

        return ScrapeResult(json_payloads=json_payloads_plain, html=html_plain)

    def _playwright_fetch_deals(self) -> DealsScrapeResult:
        """Fetch the bulk/block deals page using the persistent browser profile."""
        from .browser import fetch_with_persistent_context, profile_exists

        url = self.deals_url()

        if profile_exists():
            json_payloads, html = fetch_with_persistent_context(
                url, nav_timeout_ms=self._nav_timeout_ms
            )
            return DealsScrapeResult(json_payloads=json_payloads, html=html)

        # Fallback: plain headless (likely blocked on WAF-protected sites).
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "Playwright is required for live scraping but is not installed."
            ) from exc

        json_payloads_plain: list[Any] = []
        with sync_playwright() as playwright:  # pragma: no cover
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_default_navigation_timeout(self._nav_timeout_ms)

                def _capture(response: Any) -> None:
                    if not self._looks_like_json_grid(response):
                        return
                    try:
                        json_payloads_plain.append(response.json())
                    except Exception:
                        return

                page.on("response", _capture)
                page.goto(url, wait_until="networkidle")
                html_plain = page.content()
            finally:
                browser.close()

        return DealsScrapeResult(json_payloads=json_payloads_plain, html=html_plain)

    def _playwright_fetch_mutual_fund(self, target: str) -> ScrapeResult:
        """Fetch a mutual fund's page using the persistent browser profile."""
        from .browser import fetch_with_persistent_context, profile_exists

        url = self.mutual_fund_url(target)

        if profile_exists():
            json_payloads, html = fetch_with_persistent_context(
                url, nav_timeout_ms=self._nav_timeout_ms
            )
            return ScrapeResult(json_payloads=json_payloads, html=html)

        # Fallback: plain headless.
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "Playwright is required for live scraping but is not installed."
            ) from exc

        json_payloads_plain: list[Any] = []
        with sync_playwright() as playwright:  # pragma: no cover
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_default_navigation_timeout(self._nav_timeout_ms)

                def _capture(response: Any) -> None:
                    if not self._looks_like_json_grid(response):
                        return
                    try:
                        json_payloads_plain.append(response.json())
                    except Exception:
                        return

                page.on("response", _capture)
                page.goto(url, wait_until="networkidle")
                html_plain = page.content()
            finally:
                browser.close()

        return ScrapeResult(json_payloads=json_payloads_plain, html=html_plain)

    @staticmethod
    def _looks_like_json_grid(response: Any) -> bool:  # pragma: no cover - browser
        """Heuristic: is this response a JSON data payload worth parsing?"""
        try:
            url = (response.url or "").lower()
            headers = response.headers or {}
        except Exception:  # noqa: BLE001
            return False
        content_type = str(headers.get("content-type", "")).lower()
        if "json" not in content_type:
            return False
        return any(hint in url for hint in _JSON_URL_HINTS)


__all__ = [
    "TrendlyneScraper",
    "ScrapeResult",
    "DealsScrapeResult",
    "Fetcher",
    "DealsFetcher",
    "MutualFundFetcher",
    "DEFAULT_BASE_URL",
]
