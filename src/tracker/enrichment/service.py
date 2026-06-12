"""Enrichment_Service - supplementary stock data from Yahoo Finance.

The :class:`EnrichmentService` retrieves supplementary stock information for a
set of stock identifiers through a :class:`~tracker.enrichment.provider.PriceDataProvider`
(default: yfinance), running every per-stock lookup through the shared
:class:`~tracker.retry.RetryHandler`, and caches the results in the Data_Store
(design "Enrichment_Service").

Per-stock outcomes follow the design's graceful-degradation rules so a single
stock never aborts the batch:

- **success with data** -> cache the enrichment payload and count it as
  *enriched* (Requirement 8.1).
- **no data** (the provider returns ``None`` / an empty payload) -> mark the
  stock ``enrichment_status = "no_data"``, treat the enrichment as *completed*
  (not failed), and continue (Requirement 8.3).
- **terminal failure** (the provider keeps raising until the Retry_Policy is
  exhausted) -> record an enrichment error for that stock and continue with the
  remaining stocks (Requirement 8.2).

DataStore coupling note
------------------------
The full ``DataStore`` (spec task 4.2) is implemented separately. This service
depends only on the minimal :class:`EnrichmentStore` surface it actually needs:
``attach_enrichment(stock_id, data)`` to cache results (the interface named in
the design) and ``record_enrichment_error(stock_id, message)`` to record a
terminal per-stock failure. Any object providing those two methods (including
the real ``DataStore``) satisfies the dependency.

Requirements: 8.1, 8.2, 8.3.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable

from tracker.retry import RetryHandler

from .provider import Exchange, PriceDataProvider, StockInfo, SymbolMapper


class EnrichmentStatus(str, Enum):
    """The terminal status recorded for a stock after an enrichment attempt."""

    ENRICHED = "enriched"
    NO_DATA = "no_data"
    ERROR = "error"


@dataclass(frozen=True)
class EnrichmentData:
    """The enrichment payload cached against a stock in the Data_Store.

    ``yahoo_symbol`` is the symbol the provider was queried with (stored so the
    mapping can be reviewed/corrected), ``status`` is the terminal
    :class:`EnrichmentStatus` value, and ``info`` carries the retrieved
    :class:`~tracker.enrichment.provider.StockInfo` on success (``None`` when
    there was no data).
    """

    yahoo_symbol: str
    status: EnrichmentStatus
    info: StockInfo | None = None


@runtime_checkable
class EnrichmentStore(Protocol):
    """The minimal Data_Store surface the Enrichment_Service depends on.

    The real ``DataStore`` (spec task 4.2) provides these; tests can supply any
    object with the same two methods.
    """

    def attach_enrichment(self, stock_id: str, data: EnrichmentData) -> None:
        """Cache the enrichment result for ``stock_id`` (Requirements 8.1, 8.3)."""
        ...

    def record_enrichment_error(self, stock_id: str, message: str) -> None:
        """Record a terminal enrichment failure for ``stock_id`` (Requirement 8.2)."""
        ...


@dataclass(frozen=True)
class EnrichmentItemResult:
    """The per-stock outcome of an enrichment attempt."""

    stock_id: str
    yahoo_symbol: str
    status: EnrichmentStatus
    message: str | None = None


@dataclass
class EnrichmentSummary:
    """Aggregate outcome of an :meth:`EnrichmentService.enrich` batch.

    ``enriched``, ``no_data``, and ``errors`` are mutually exclusive counts that
    sum to the number of processed stock identifiers. ``details`` holds the
    per-stock :class:`EnrichmentItemResult` in processing order. Both
    *enriched* and *no_data* are considered completed (Requirement 8.3); only
    *errors* are terminal failures (Requirement 8.2).
    """

    enriched: int = 0
    no_data: int = 0
    errors: int = 0
    details: list[EnrichmentItemResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        """Total number of stock identifiers processed."""
        return self.enriched + self.no_data + self.errors

    @property
    def completed(self) -> int:
        """Stocks treated as completed (enriched plus no-data)."""
        return self.enriched + self.no_data


class EnrichmentService:
    """Enriches stocks with Yahoo Finance data via a provider and the Retry_Handler.

    Construct with a :class:`~tracker.enrichment.provider.PriceDataProvider`, an
    :class:`EnrichmentStore` (the Data_Store), and a
    :class:`~tracker.retry.RetryHandler`. A :class:`SymbolMapper` resolves
    Trendlyne stock identifiers to Yahoo symbols; if none is supplied the
    provider's own mapper is used when it exposes one, otherwise a default
    mapper is created.
    """

    def __init__(
        self,
        provider: PriceDataProvider,
        store: EnrichmentStore,
        retry_handler: RetryHandler,
        *,
        mapper: SymbolMapper | None = None,
        default_exchange: Exchange = Exchange.NSE,
    ) -> None:
        self._provider = provider
        self._store = store
        self._retry = retry_handler
        if mapper is not None:
            self._mapper = mapper
        else:
            provider_mapper = getattr(provider, "mapper", None)
            self._mapper = (
                provider_mapper
                if isinstance(provider_mapper, SymbolMapper)
                else SymbolMapper(default_exchange=default_exchange)
            )

    @property
    def mapper(self) -> SymbolMapper:
        """The :class:`SymbolMapper` used to resolve/correct Yahoo symbols."""
        return self._mapper

    def enrich(self, stock_ids: list[str]) -> EnrichmentSummary:
        """Enrich each stock in ``stock_ids`` and return an :class:`EnrichmentSummary`.

        For every stock identifier the Yahoo symbol is resolved via the mapper
        and the provider's ``get_stock_info`` is run through the Retry_Handler.
        A successful lookup with data is cached and counted as *enriched*
        (Requirement 8.1); a successful lookup with no data marks the stock
        ``no_data`` and is treated as completed (Requirement 8.3); a terminal
        failure records an enrichment error and processing continues with the
        remaining stocks (Requirement 8.2).
        """
        summary = EnrichmentSummary()
        for stock_id in stock_ids:
            self._enrich_one(stock_id, summary)
        return summary

    def _enrich_one(self, stock_id: str, summary: EnrichmentSummary) -> None:
        symbol = self._mapper.to_yahoo_symbol(stock_id)

        result = self._retry.run(
            lambda: self._provider.get_stock_info(symbol),
            op_name=f"enrich:{stock_id}",
        )

        # Terminal failure after the Retry_Policy is exhausted (Requirement 8.2).
        if not result.is_success:
            message = self._format_error(result.error)
            self._record_error(stock_id, symbol, message, summary)
            return

        info = result.value
        # No data for this symbol: mark no_data, treat as completed (Requirement 8.3).
        if info is None or info.is_empty:
            self._cache(
                stock_id,
                EnrichmentData(yahoo_symbol=symbol, status=EnrichmentStatus.NO_DATA),
                summary,
                count_status=EnrichmentStatus.NO_DATA,
            )
            return

        # Success with data: cache the payload and count as enriched (Requirement 8.1).
        self._cache(
            stock_id,
            EnrichmentData(
                yahoo_symbol=symbol, status=EnrichmentStatus.ENRICHED, info=info
            ),
            summary,
            count_status=EnrichmentStatus.ENRICHED,
        )

    def _cache(
        self,
        stock_id: str,
        data: EnrichmentData,
        summary: EnrichmentSummary,
        *,
        count_status: EnrichmentStatus,
    ) -> None:
        """Cache ``data`` in the store and record the per-stock outcome.

        If the store raises while caching (a retention/IO failure), the stock is
        recorded as an enrichment error and the batch continues, preserving the
        record-and-continue contract rather than aborting the run.
        """
        try:
            self._store.attach_enrichment(stock_id, data)
        except Exception as exc:  # noqa: BLE001 - record-and-continue by design
            self._record_error(
                stock_id,
                data.yahoo_symbol,
                f"failed to cache enrichment: {exc}",
                summary,
            )
            return

        summary.details.append(
            EnrichmentItemResult(
                stock_id=stock_id,
                yahoo_symbol=data.yahoo_symbol,
                status=count_status,
            )
        )
        if count_status is EnrichmentStatus.ENRICHED:
            summary.enriched += 1
        else:
            summary.no_data += 1

    def _record_error(
        self,
        stock_id: str,
        symbol: str,
        message: str,
        summary: EnrichmentSummary,
    ) -> None:
        """Record an enrichment error for ``stock_id`` and count it (Requirement 8.2)."""
        try:
            self._store.record_enrichment_error(stock_id, message)
        except Exception:  # noqa: BLE001 - never let error recording abort the batch
            pass
        summary.errors += 1
        summary.details.append(
            EnrichmentItemResult(
                stock_id=stock_id,
                yahoo_symbol=symbol,
                status=EnrichmentStatus.ERROR,
                message=message,
            )
        )

    @staticmethod
    def _format_error(error: BaseException | None) -> str:
        if error is None:
            return "enrichment failed after exhausting the retry policy"
        return f"{type(error).__name__}: {error}"


__all__ = [
    "EnrichmentStatus",
    "EnrichmentData",
    "EnrichmentStore",
    "EnrichmentItemResult",
    "EnrichmentSummary",
    "EnrichmentService",
]
