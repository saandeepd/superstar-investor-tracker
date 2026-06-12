"""Scraper - Playwright-based hybrid extraction (XHR interception with DOM fallback).

Importing from ``tracker.scraper`` gives the :class:`Scraper` protocol, the
concrete :class:`TrendlyneScraper` (with its :class:`ScrapeResult` material and
``Fetcher`` injection point), and the pure, browser-free parsing helpers that
turn JSON payloads or rendered HTML into :class:`~tracker.models.RawRecord`
rows.
"""

from __future__ import annotations

from .base import Scraper
from .parsing import (
    column_maps_from_html,
    column_maps_from_json,
    records_from_html,
    records_from_json,
    resolve_column_value,
)
from .trendlyne import (
    DEFAULT_BASE_URL,
    DealsFetcher,
    DealsScrapeResult,
    Fetcher,
    MutualFundFetcher,
    ScrapeResult,
    TrendlyneScraper,
)

__all__ = [
    "Scraper",
    "TrendlyneScraper",
    "ScrapeResult",
    "DealsScrapeResult",
    "Fetcher",
    "DealsFetcher",
    "MutualFundFetcher",
    "DEFAULT_BASE_URL",
    "records_from_json",
    "records_from_html",
    "column_maps_from_json",
    "column_maps_from_html",
    "resolve_column_value",
]
