"""Driver: collect all individual investors through the full pipeline into a clean DB.

Uses parallel fetching + the staged pipeline (filter/reduce/transform/enrich/load)
so the DB ends up with clean normalized data across all investors, enabling the
cross-investor analytics (consensus, overlap, backtest).
"""
from __future__ import annotations

import os
import sys
from tracker.scraper.browser import fetch_with_persistent_context
from tracker.scraper.parallel import fetch_batch
from tracker.scraper.superstar import extract_holdings_from_page
from tracker.scraper.discovery import DiscoveryCache
from tracker.analysis.returns import PriceCache
from tracker.pipeline import run_pipeline
from tracker.store.database import init_db
from tracker.scraper.parsing import records_from_html  # noqa
from playwright.sync_api import sync_playwright

DB_PATH = "/home/kiro/Kite/tracker_clean.db"


def entity_from_url(url: str) -> str:
    import re
    m = re.search(r"/latest/(.+?)-portfolio/?$", url)
    if m:
        return m.group(1).replace("-", " ").title()
    return url


def main():
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    engine = init_db(DB_PATH)

    cache = DiscoveryCache.load()
    if cache is None:
        print("No discovery cache. Run `python -m tracker discover` first.")
        return 1

    investors = cache.individual  # list[InvestorProfile]
    # Optionally limit for a faster demo via argv
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else len(investors)
    investors = investors[:limit]
    print(f"Collecting {len(investors)} individual investors through the pipeline...")

    provider = PriceCache()
    profile = "/home/kiro/.tracker-browser-profile"

    total_positions = 0
    total_ts = 0

    # Process in parallel batches of 3 using one shared browser context
    urls = [inv.url for inv in investors]
    BATCH = 6  # fetch 6 at a time (concurrency 3 inside)
    for start in range(0, len(urls), BATCH):
        batch_urls = urls[start:start + BATCH]
        batch_invs = investors[start:start + BATCH]
        results = fetch_batch(batch_urls, concurrency=3, nav_timeout_ms=45000)

        # Parse each page's HTML into HoldingSeries, then run pipeline
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                user_data_dir=profile, headless=False,
                args=["--disable-blink-features=AutomationControlled"],
                viewport={"width": 1280, "height": 800},
            )
            try:
                for inv, res in zip(batch_invs, results):
                    if not res.html:
                        print(f"  SKIP {inv.name}: no html ({res.error})")
                        continue
                    # Re-render the captured HTML in a page to reuse the extractor
                    page = ctx.new_page()
                    page.set_content(res.html)
                    holdings = extract_holdings_from_page(page)
                    page.close()
                    if not holdings:
                        print(f"  {inv.name}: 0 holdings extracted")
                        continue
                    result = run_pipeline(
                        investor=entity_from_url(inv.url),
                        category="individual",
                        holdings=holdings,
                        price_provider=provider,
                        load_to_db=engine,
                    )
                    ts = len(result.timeseries_rows)
                    pos = len(result.positions)
                    total_positions += pos
                    total_ts += ts
                    print(f"  {entity_from_url(inv.url)[:35]:35s} pos={pos:3d} ts={ts:4d}")
            finally:
                ctx.close()

    print(f"\nDONE. Total positions: {total_positions}, timeseries rows: {total_ts}")
    print(f"Clean DB: {DB_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
