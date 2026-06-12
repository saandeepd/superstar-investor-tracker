"""Returns analytics for superstar holdings.

This module turns a :class:`~tracker.scraper.superstar.HoldingSeries` (the
quarterly shareholding time series of a stock an investor holds or held) into a
realized/unrealized **return** and aggregates those per-position returns into an
:class:`InvestorScorecard`.

Methodology (return definition)
-------------------------------
Shareholding is disclosed roughly :data:`INVESTABLE_LAG_DAYS` (45) days *after*
the quarter ends. An investor reading the disclosure could only have acted on it
after publication, so the "investable" entry date is::

    entry_investable_date = entry_quarter.quarter_end + 45 days

Anchoring the entry price at that date (rather than at quarter-end) avoids
look-ahead bias. The same 45-day lag is applied to an exit quarter for EXITED
positions.

- ``P_entry`` is the first available close on/after ``entry_investable_date``.
- For ACTIVE positions ``P_exit`` is the *current* price.
- For EXITED positions ``P_exit`` is the first available close on/after the exit
  quarter's ``quarter_end + 45 days`` (falling back to the current price when
  the exit quarter or its price cannot be determined).
- A position is **evaluable** only when both prices exist and ``P_entry`` is
  non-zero; otherwise it is **excluded** (no price data).

Price data is fetched lazily from yfinance through :class:`PriceCache`, which
persists results on disk so a ``(ticker, date)`` pair is never re-fetched
(past prices never change). Any yfinance error is swallowed and surfaced as
``None`` (record-and-continue), so analytics degrade gracefully offline.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

from tracker.scraper.superstar import HoldingSeries, QuarterHolding

# Disclosure lag: shareholding for a quarter is published ~45 days after the
# quarter ends, so the earliest an investor could have acted ("investable" date)
# is the quarter end plus this many days. Used to avoid look-ahead bias.
INVESTABLE_LAG_DAYS = 45

# Default on-disk cache location. Past prices never change, so cached
# (ticker, date) lookups are reused forever; current prices use a short TTL.
DEFAULT_CACHE_PATH = Path.home() / ".tracker-price-cache.json"

# Status labels for a position's return.
STATUS_ACTIVE = "ACTIVE"
STATUS_EXITED = "EXITED"


class PriceProvider(Protocol):
    """Structural type for anything that can supply prices.

    Both the real :class:`PriceCache` and test stubs satisfy this protocol, so
    :func:`compute_position_return` and :func:`score_investor` never depend on
    yfinance directly.
    """

    def get_price_on_or_after(self, ticker_ns: str, target: date) -> float | None:
        ...

    def get_current_price(self, ticker_ns: str) -> float | None:
        ...


class PriceCache:
    """yfinance-backed price provider with on-disk JSON caching.

    Two kinds of entries are stored in a single JSON file:

    - **Historical** lookups keyed ``"{ticker}@{iso-date}"`` mapping to the
      resolved close (or ``null`` when the source returned no data for the
      window). These never expire — a past trading day's close is immutable.
    - **Current** lookups keyed ``"{ticker}@current"`` mapping to
      ``{"price": float|null, "fetched": iso-date}``; reused only on the same
      calendar day (a short TTL) so intraday/closing moves are eventually
      picked up.

    Any failure importing or calling yfinance results in ``None`` and is not
    cached (so transient/offline errors do not poison the cache).
    """

    def __init__(self, cache_path: Path | str = DEFAULT_CACHE_PATH) -> None:
        self._path = Path(cache_path)
        self._cache: dict[str, object] = self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load(self) -> dict[str, object]:
        try:
            with self._path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            # Missing or corrupt cache file: start fresh.
            return {}

    def _save(self) -> None:
        try:
            with self._path.open("w", encoding="utf-8") as fh:
                json.dump(self._cache, fh)
        except OSError:
            # A cache we cannot persist is still usable in-memory this run.
            pass

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def get_price_on_or_after(self, ticker_ns: str, target: date) -> float | None:
        """First available close on/after ``target`` for ``ticker_ns``.

        Fetches a small ``target..target+10d`` window from yfinance and returns
        the first (earliest) close in it, so weekends/holidays roll forward to
        the next trading day. The result is cached by ``(ticker, target)`` and
        reused forever.
        """
        key = f"{ticker_ns}@{target.isoformat()}"
        if key in self._cache:
            value = self._cache[key]
            return float(value) if isinstance(value, (int, float)) else None

        price = self._fetch_price_on_or_after(ticker_ns, target)
        # Cache the resolved value (including a definitive "no data" -> null);
        # _fetch returns the sentinel below only on error, which we skip.
        if price is not _FETCH_ERROR:
            self._cache[key] = price
            self._save()
            return price
        return None

    def get_current_price(self, ticker_ns: str) -> float | None:
        """Latest close for ``ticker_ns`` (cached for the current day)."""
        key = f"{ticker_ns}@current"
        today_iso = date.today().isoformat()
        entry = self._cache.get(key)
        if isinstance(entry, dict) and entry.get("fetched") == today_iso:
            value = entry.get("price")
            return float(value) if isinstance(value, (int, float)) else None

        price = self._fetch_current_price(ticker_ns)
        if price is not _FETCH_ERROR:
            self._cache[key] = {"price": price, "fetched": today_iso}
            self._save()
            return price
        return None

    # ------------------------------------------------------------------
    # yfinance access (guarded)
    # ------------------------------------------------------------------
    def _fetch_price_on_or_after(self, ticker_ns: str, target: date):
        try:
            import yfinance  # type: ignore

            start = target
            end = target + timedelta(days=10)
            hist = yfinance.Ticker(ticker_ns).history(
                start=start.isoformat(), end=end.isoformat()
            )
            if hist is None or hist.empty or "Close" not in hist:
                return None  # definitive: no data in window
            closes = hist["Close"].dropna()
            if closes.empty:
                return None
            return float(closes.iloc[0])
        except Exception:  # noqa: BLE001 - record-and-continue
            return _FETCH_ERROR

    def _fetch_current_price(self, ticker_ns: str):
        try:
            import yfinance  # type: ignore

            hist = yfinance.Ticker(ticker_ns).history(period="5d")
            if hist is None or hist.empty or "Close" not in hist:
                return None
            closes = hist["Close"].dropna()
            if closes.empty:
                return None
            return float(closes.iloc[-1])
        except Exception:  # noqa: BLE001 - record-and-continue
            return _FETCH_ERROR


# Sentinel distinguishing "fetch failed, do not cache" from "no data, cache
# null". Module-private; never returned to callers.
_FETCH_ERROR = object()


@dataclass
class PositionReturn:
    """Realized/unrealized return of a single holding position."""

    stock_name: str
    ticker: str | None
    status: str  # STATUS_ACTIVE or STATUS_EXITED
    entry_quarter_key: str
    entry_date: date
    entry_price: float
    exit_price: float
    total_return_pct: float
    cagr_pct: float
    holding_days: int
    latest_holding_pct: float | None


@dataclass
class InvestorScorecard:
    """Aggregate return statistics for one investor."""

    investor: str
    category: str
    total_positions: int
    evaluable_positions: int
    excluded_positions: int
    win_count: int
    win_rate_pct: float | None
    avg_return_pct: float | None
    median_return_pct: float | None
    avg_cagr_pct: float | None
    best_position: PositionReturn | None
    worst_position: PositionReturn | None


def _find_exit_quarter(holding: HoldingSeries) -> QuarterHolding | None:
    """Quarter at which an EXITED position went to zero.

    Scans newest-first and returns the first quarter whose holding is ``0`` or
    ``None`` that follows (is more recent than) a positive quarter — i.e. the
    first zeroed quarter "after having been positive". Returns ``None`` if no
    such quarter exists (e.g. the position never went positive).
    """
    series = holding.series
    for i, q in enumerate(series):
        if q.holding_pct is None or q.holding_pct == 0:
            # Is there a positive holding in an older (later-listed) quarter?
            if any(
                older.holding_pct is not None and older.holding_pct > 0
                for older in series[i + 1 :]
            ):
                return q
    return None


def compute_position_return(
    holding: HoldingSeries, price_provider: PriceProvider
) -> PositionReturn | None:
    """Compute the return of a single position, or ``None`` if not evaluable.

    Returns ``None`` when the position has no entry quarter or no ticker (not
    evaluable), or when the required prices are missing/zero (excluded — no
    price data). See the module docstring for the full methodology.
    """
    entry = holding.entry_quarter
    if entry is None or not holding.ticker:
        return None

    ticker_ns = f"{holding.ticker}.{holding.exchange_hint or 'NS'}"
    entry_investable_date = entry.quarter_end + timedelta(days=INVESTABLE_LAG_DAYS)
    p_entry = price_provider.get_price_on_or_after(ticker_ns, entry_investable_date)

    if holding.is_active:
        status = STATUS_ACTIVE
        exit_date = date.today()
        p_exit = price_provider.get_current_price(ticker_ns)
    else:
        status = STATUS_EXITED
        exit_quarter = _find_exit_quarter(holding)
        p_exit = None
        exit_date = None
        if exit_quarter is not None:
            exit_date = exit_quarter.quarter_end + timedelta(days=INVESTABLE_LAG_DAYS)
            p_exit = price_provider.get_price_on_or_after(ticker_ns, exit_date)
        if p_exit is None:
            # Fall back to the current price when the exit quarter or its price
            # cannot be determined.
            exit_date = date.today()
            p_exit = price_provider.get_current_price(ticker_ns)

    if p_entry is None or p_exit is None or p_entry == 0:
        return None  # excluded: no usable price data

    total_return_pct = (p_exit - p_entry) / p_entry * 100.0
    holding_days = (exit_date - entry_investable_date).days

    if holding_days >= 30:
        cagr_pct = ((p_exit / p_entry) ** (365.25 / holding_days) - 1) * 100.0
    else:
        # Too short to annualize meaningfully; report the raw return.
        cagr_pct = total_return_pct

    return PositionReturn(
        stock_name=holding.stock_name,
        ticker=holding.ticker,
        status=status,
        entry_quarter_key=entry.quarter_key,
        entry_date=entry_investable_date,
        entry_price=p_entry,
        exit_price=p_exit,
        total_return_pct=total_return_pct,
        cagr_pct=cagr_pct,
        holding_days=holding_days,
        latest_holding_pct=holding.latest_holding_pct,
    )


def score_investor(
    investor: str,
    category: str,
    holdings: list[HoldingSeries],
    price_provider: PriceProvider,
) -> InvestorScorecard:
    """Aggregate per-position returns into an :class:`InvestorScorecard`.

    Each holding is evaluated with :func:`compute_position_return`. Positions
    that return ``None`` are counted as *excluded* (no price data / not
    evaluable). Win rate, average/median return, and average CAGR are computed
    over the *evaluable* positions; best/worst are by total return.
    """
    total_positions = len(holdings)
    evaluated: list[PositionReturn] = []
    for holding in holdings:
        result = compute_position_return(holding, price_provider)
        if result is not None:
            evaluated.append(result)

    evaluable_positions = len(evaluated)
    excluded_positions = total_positions - evaluable_positions

    if evaluable_positions == 0:
        return InvestorScorecard(
            investor=investor,
            category=category,
            total_positions=total_positions,
            evaluable_positions=0,
            excluded_positions=excluded_positions,
            win_count=0,
            win_rate_pct=None,
            avg_return_pct=None,
            median_return_pct=None,
            avg_cagr_pct=None,
            best_position=None,
            worst_position=None,
        )

    returns = [p.total_return_pct for p in evaluated]
    cagrs = [p.cagr_pct for p in evaluated]
    win_count = sum(1 for r in returns if r > 0)

    return InvestorScorecard(
        investor=investor,
        category=category,
        total_positions=total_positions,
        evaluable_positions=evaluable_positions,
        excluded_positions=excluded_positions,
        win_count=win_count,
        win_rate_pct=100.0 * win_count / evaluable_positions,
        avg_return_pct=statistics.fmean(returns),
        median_return_pct=statistics.median(returns),
        avg_cagr_pct=statistics.fmean(cagrs),
        best_position=max(evaluated, key=lambda p: p.total_return_pct),
        worst_position=min(evaluated, key=lambda p: p.total_return_pct),
    )


__all__ = [
    "INVESTABLE_LAG_DAYS",
    "PriceCache",
    "PriceProvider",
    "PositionReturn",
    "InvestorScorecard",
    "compute_position_return",
    "score_investor",
]
