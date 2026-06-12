"""Price/stock data provider abstraction and the yfinance-backed adapter.

The Enrichment_Service retrieves supplementary stock information from Yahoo
Finance behind the :class:`PriceDataProvider` protocol so a different backend
can be swapped in later without touching callers (design "Enrichment_Service").

This module provides:

- :class:`StockInfo` / :class:`PricePoint` - the small value objects the
  provider returns.
- :class:`Exchange` - the Indian exchanges whose tickers map to a Yahoo suffix
  (NSE -> ``.NS``, BSE -> ``.BO``).
- :class:`SymbolMapper` - maps Trendlyne stock identifiers to Yahoo symbols and
  *stores* every resolved mapping so it can be inspected and corrected
  (Requirement 8.1).
- :class:`PriceDataProvider` - the protocol the Enrichment_Service depends on.
- :class:`YFinanceProvider` - the default implementation. The ``yfinance``
  import is lazy/guarded so importing this module (and tests that inject a fake
  ticker factory) never requires the package or the network.

Requirements: 8.1 (retrieve supplementary stock info from Yahoo Finance and
associate it with the stock; symbol mapping stored for correction).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from typing import Any, Callable, Protocol, runtime_checkable


class Exchange(str, Enum):
    """An Indian exchange whose ticker maps to a Yahoo Finance suffix.

    Yahoo Finance distinguishes the two Indian exchanges by symbol suffix:
    NSE-listed tickers use ``.NS`` and BSE-listed tickers use ``.BO``.
    """

    NSE = "NSE"
    BSE = "BSE"

    @property
    def yahoo_suffix(self) -> str:
        """The Yahoo Finance symbol suffix for this exchange."""
        return ".NS" if self is Exchange.NSE else ".BO"


@dataclass(frozen=True)
class StockInfo:
    """Supplementary stock information retrieved from Yahoo Finance.

    Every field is optional because Yahoo's payload is layout-sensitive and may
    omit values for a given symbol. ``name`` is the company name, ``industry``
    and ``sector`` describe the classification used by the industry-focus
    analysis, and ``market_cap`` is the reported market capitalization.
    """

    symbol: str
    name: str | None = None
    industry: str | None = None
    sector: str | None = None
    market_cap: float | None = None
    currency: str | None = None
    exchange: str | None = None

    @property
    def is_empty(self) -> bool:
        """True when no substantive field was populated (treated as "no data")."""
        return all(
            getattr(self, f) is None
            for f in ("name", "industry", "sector", "market_cap", "currency", "exchange")
        )


@dataclass(frozen=True)
class PricePoint:
    """A single daily close price used by the success-rate analysis."""

    date: date
    close_price: float


class SymbolMapper:
    """Maps Trendlyne stock identifiers to Yahoo Finance symbols.

    The mapping rule appends the exchange suffix (NSE -> ``.NS``, BSE -> ``.BO``)
    to the bare ticker. Every resolved mapping is stored so it can be inspected
    and corrected: callers can pin or fix an entry with :meth:`set_override`,
    which always wins over the derived value (Requirement 8.1).
    """

    def __init__(
        self,
        *,
        default_exchange: Exchange = Exchange.NSE,
        overrides: dict[str, str] | None = None,
    ) -> None:
        self._default_exchange = default_exchange
        # Explicit corrections: stock_id -> yahoo_symbol. These always win.
        self._overrides: dict[str, str] = dict(overrides or {})
        # Every mapping resolved so far (derived or overridden), stored so the
        # set of in-use symbols can be reviewed and corrected.
        self._resolved: dict[str, str] = {}

    @property
    def default_exchange(self) -> Exchange:
        return self._default_exchange

    def to_yahoo_symbol(
        self, stock_id: str, exchange: Exchange | None = None
    ) -> str:
        """Resolve ``stock_id`` to a Yahoo symbol and store the resolution.

        An explicit override (see :meth:`set_override`) takes precedence. A
        ``stock_id`` that already carries a Yahoo suffix is used as-is.
        Otherwise the bare ticker is upper-cased and the suffix for ``exchange``
        (or the configured default) is appended.
        """
        if stock_id in self._overrides:
            symbol = self._overrides[stock_id]
        else:
            symbol = self._derive(stock_id, exchange or self._default_exchange)
        self._resolved[stock_id] = symbol
        return symbol

    @staticmethod
    def _derive(stock_id: str, exchange: Exchange) -> str:
        ticker = stock_id.strip()
        upper = ticker.upper()
        if upper.endswith(".NS") or upper.endswith(".BO"):
            # Already a Yahoo symbol; normalize the suffix casing only.
            return ticker[: -3] + upper[-3:]
        return upper + exchange.yahoo_suffix

    def set_override(self, stock_id: str, yahoo_symbol: str) -> None:
        """Pin or correct the Yahoo symbol for ``stock_id``.

        The override is recorded as the resolved mapping immediately so a
        correction is reflected even before the next :meth:`to_yahoo_symbol`.
        """
        self._overrides[stock_id] = yahoo_symbol
        self._resolved[stock_id] = yahoo_symbol

    def get_override(self, stock_id: str) -> str | None:
        """Return the explicit override for ``stock_id``, if any."""
        return self._overrides.get(stock_id)

    @property
    def overrides(self) -> dict[str, str]:
        """A copy of the explicit corrections currently in effect."""
        return dict(self._overrides)

    @property
    def resolved(self) -> dict[str, str]:
        """A copy of every ``stock_id -> yahoo_symbol`` mapping resolved so far."""
        return dict(self._resolved)


@runtime_checkable
class PriceDataProvider(Protocol):
    """Supplies supplementary stock information and price history.

    Implementations take an already-resolved Yahoo ``symbol``. ``get_stock_info``
    returns ``None`` when the backend has no data for the symbol;
    ``get_price_history`` returns an empty list when no prices are available for
    the requested window.
    """

    def get_stock_info(self, symbol: str) -> StockInfo | None: ...

    def get_price_history(
        self, symbol: str, start: date, end: date
    ) -> list[PricePoint]: ...


def _load_yfinance() -> Any:
    """Import ``yfinance`` lazily so importing this module never requires it.

    Raises a clear :class:`RuntimeError` if the package is not installed, so the
    Enrichment_Service can record the failure and continue (Requirement 8.2)
    rather than crash at import time.
    """
    try:
        import yfinance  # noqa: PLC0415 - intentional lazy import
    except ImportError as exc:  # pragma: no cover - environment-dependent
        raise RuntimeError(
            "yfinance is required for live enrichment but is not installed."
        ) from exc
    return yfinance


class YFinanceProvider:
    """A :class:`PriceDataProvider` backed by the ``yfinance`` library.

    ``yfinance`` is imported lazily through ``ticker_factory`` so this class can
    be constructed (and unit-tested with a fake factory) without the package or
    the network. It carries a :class:`SymbolMapper` so callers can resolve and
    correct Trendlyne-identifier-to-Yahoo-symbol mappings via :meth:`mapper`.
    """

    def __init__(
        self,
        *,
        mapper: SymbolMapper | None = None,
        ticker_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self._mapper = mapper if mapper is not None else SymbolMapper()
        self._ticker_factory = ticker_factory

    @property
    def mapper(self) -> SymbolMapper:
        """The :class:`SymbolMapper` used to resolve/correct Yahoo symbols."""
        return self._mapper

    def resolve_symbol(self, stock_id: str, exchange: Exchange | None = None) -> str:
        """Convenience wrapper over the mapper for ``stock_id`` resolution."""
        return self._mapper.to_yahoo_symbol(stock_id, exchange)

    def _ticker(self, symbol: str) -> Any:
        if self._ticker_factory is not None:
            return self._ticker_factory(symbol)
        yfinance = _load_yfinance()
        return yfinance.Ticker(symbol)

    def get_stock_info(self, symbol: str) -> StockInfo | None:
        """Return :class:`StockInfo` for ``symbol`` or ``None`` when no data.

        Reads the ticker's ``info`` mapping and maps the relevant Yahoo keys
        onto :class:`StockInfo`. An empty/absent payload yields ``None`` so the
        Enrichment_Service can mark the stock as having no enrichment data
        (Requirement 8.3).
        """
        ticker = self._ticker(symbol)
        info = getattr(ticker, "info", None)
        if not info or not isinstance(info, dict):
            return None
        stock_info = StockInfo(
            symbol=symbol,
            name=info.get("longName") or info.get("shortName"),
            industry=info.get("industry"),
            sector=info.get("sector"),
            market_cap=info.get("marketCap"),
            currency=info.get("currency"),
            exchange=info.get("exchange"),
        )
        return None if stock_info.is_empty else stock_info

    def get_price_history(
        self, symbol: str, start: date, end: date
    ) -> list[PricePoint]:
        """Return daily close prices for ``symbol`` in ``[start, end]``.

        ``yfinance``'s ``history`` treats ``end`` as exclusive, so one day is
        added to make the requested ``end`` inclusive. Returns an empty list
        when no prices are available for the window.
        """
        ticker = self._ticker(symbol)
        frame = ticker.history(start=start, end=end + timedelta(days=1))
        if frame is None or getattr(frame, "empty", True):
            return []
        points: list[PricePoint] = []
        for index, close in zip(frame.index, frame["Close"]):
            point_date = index.date() if hasattr(index, "date") else index
            points.append(PricePoint(date=point_date, close_price=float(close)))
        return points


__all__ = [
    "Exchange",
    "StockInfo",
    "PricePoint",
    "SymbolMapper",
    "PriceDataProvider",
    "YFinanceProvider",
]
