"""Scraper protocol shared by the concrete source scrapers.

The :class:`Scraper` protocol defines the collection surface the orchestrator
depends on, independent of the underlying automation tool. The concrete
:class:`~tracker.scraper.trendlyne.TrendlyneScraper` implements it with a
Playwright-backed hybrid (XHR-interception + DOM-fallback) strategy.

Each method yields :class:`~tracker.models.RawRecord` rows lazily so a long
collection run can stream records to the Schema_Manager without buffering an
entire source in memory.
"""

from __future__ import annotations

from typing import Iterator, Protocol, runtime_checkable

from tracker.models import RawRecord, SuperstarCategory


@runtime_checkable
class Scraper(Protocol):
    """The collection surface a source scraper must provide."""

    def collect_superstar_holdings(
        self, category: SuperstarCategory, targets: list[str]
    ) -> Iterator[RawRecord]:
        """Yield one :class:`RawRecord` per stock held by each target superstar."""
        ...

    def collect_bulk_block_deals(self) -> Iterator[RawRecord]:
        """Yield one :class:`RawRecord` per reported bulk/block deal."""
        ...

    def collect_mutual_fund_holdings(
        self, targets: list[str]
    ) -> Iterator[RawRecord]:
        """Yield one :class:`RawRecord` per mutual-fund holding change."""
        ...


__all__ = ["Scraper"]
