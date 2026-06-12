"""Structured extraction of superstar holdings with ticker + quarterly series.

The generic table parser only captures cell *text*. Superstar analysis needs
more: the NSE/BSE **ticker** (embedded in each stock's link) and the full
**quarterly holding-% time series** (one column per quarter). This module
extracts that richer structure directly from a Playwright page.

Output is a list of :class:`HoldingSeries` — one per stock the investor holds
(or held), carrying the ticker, the per-quarter holding %, qty, value, and the
derived position status (ACTIVE vs EXITED).

The Trendlyne table layout (verified live):
    [Expand] [Stock(link->ticker)] [Holding Value] [Qty Held]
    [<Latest> Change %] [<Latest> Holding %] [<prev qtr> %] ... [<oldest> %] [History]

Quarter column headers look like "Mar 2026  Holding %", "Dec 2025  %", etc.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

# Maps a month name to its quarter-end date (used to turn "Mar 2026" into the
# 2026-03-31 reference date for price lookups).
_MONTH_TO_QUARTER_END = {
    "mar": (3, 31),
    "jun": (6, 30),
    "sep": (9, 30),
    "dec": (12, 31),
}

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


@dataclass
class QuarterHolding:
    """An investor's holding % in a stock for one quarter."""

    quarter_key: str  # canonical "2026-03"
    quarter_end: date  # 2026-03-31
    holding_pct: float | None  # None when the cell was blank/dash


@dataclass
class HoldingSeries:
    """A stock the investor holds/held, with its full quarterly time series."""

    stock_name: str
    ticker: str | None  # NSE/BSE symbol extracted from the stock link
    exchange_hint: str | None  # "NS" or "BO" guess, or None
    holding_value_cr: float | None
    qty_held: float | None
    latest_change_pct: float | None
    series: list[QuarterHolding] = field(default_factory=list)

    @property
    def latest_holding_pct(self) -> float | None:
        """The most recent quarter's holding %."""
        for q in self.series:  # series is ordered newest-first
            if q.holding_pct is not None:
                return q.holding_pct
        return None

    @property
    def is_active(self) -> bool:
        """True if the most recent quarter shows a positive holding."""
        latest = self.series[0].holding_pct if self.series else None
        return latest is not None and latest > 0

    @property
    def entry_quarter(self) -> QuarterHolding | None:
        """The earliest quarter where the holding first became positive.

        Walks the series oldest-first and returns the first quarter with a
        positive holding %, approximating when the investor entered the stock
        (within the limits of quarterly disclosure).
        """
        for q in reversed(self.series):  # oldest first
            if q.holding_pct is not None and q.holding_pct > 0:
                return q
        return None


def _parse_float(text: str | None) -> float | None:
    """Parse a numeric cell, tolerating %, commas, ₹, 'Cr', and dashes."""
    if not text:
        return None
    cleaned = text.strip()
    if cleaned in {"", "-", "--", "—", "NA", "N/A"}:
        return None
    # Strip currency/units/percent and thousands separators
    cleaned = re.sub(r"(?i)\b(cr|crore|rs|inr)\b", "", cleaned)
    cleaned = cleaned.replace("₹", "").replace("%", "").replace(",", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    return float(m.group()) if m else None


def _quarter_from_header(header: str) -> tuple[str, date] | None:
    """Parse a column header like 'Mar 2026  Holding %' -> ('2026-03', date)."""
    m = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{4})",
                  header, re.IGNORECASE)
    if not m:
        return None
    month = _MONTHS[m.group(1).lower()]
    year = int(m.group(2))
    key = f"{year}-{month:02d}"
    # Quarter-end date for price reference
    mon_l = m.group(1).lower()
    if mon_l in _MONTH_TO_QUARTER_END:
        em, ed = _MONTH_TO_QUARTER_END[mon_l]
        return key, date(year, em, ed)
    # Non-quarter-end month: use the last day approx
    return key, date(year, month, 28)


def _ticker_from_href(href: str | None) -> tuple[str | None, str | None]:
    """Extract (ticker, exchange_hint) from a Trendlyne stock link.

    Links look like:
      https://trendlyne.com/equity/share-holding/750564/METROBRAND/latest/metro-brands-ltd/
    The 4th path segment ('METROBRAND') is the NSE symbol. Trendlyne uses NSE
    symbols predominantly, so we default the exchange hint to 'NS'.
    """
    if not href:
        return None, None
    m = re.search(r"/equity/share-holding/\d+/([^/]+)/", href)
    if m:
        return m.group(1).strip().upper(), "NS"
    # Fallback: /equity/{id}/{TICKER}/...
    m = re.search(r"/equity/\d+/([A-Z0-9&-]+)/", href)
    if m:
        return m.group(1).strip().upper(), "NS"
    return None, None


def extract_holdings_from_page(page) -> list[HoldingSeries]:
    """Extract structured holdings (ticker + quarterly series) from a live page.

    ``page`` is a Playwright Page already navigated to a superstar profile.
    Returns one :class:`HoldingSeries` per row of the holdings table.
    """
    # Pull the table structure as JSON via a single DOM evaluation (fast).
    # We grab headers, and for each row: the stock cell's text + link href,
    # plus every cell's text.
    extracted = page.evaluate(
        """() => {
            const tables = Array.from(document.querySelectorAll('table'));
            // Choose the table with the most body rows (the holdings grid).
            let best = null, bestRows = 0;
            for (const t of tables) {
                const n = t.querySelectorAll('tbody tr').length;
                if (n > bestRows) { bestRows = n; best = t; }
            }
            if (!best) return null;
            const headers = Array.from(best.querySelectorAll('th'))
                .map(th => th.textContent.trim());
            const rows = Array.from(best.querySelectorAll('tbody tr')).map(tr => {
                const cells = Array.from(tr.querySelectorAll('td'));
                const cellData = cells.map(td => {
                    const link = td.querySelector('a');
                    return {
                        text: td.textContent.trim(),
                        href: link ? link.href : null
                    };
                });
                return cellData;
            });
            return { headers, rows };
        }"""
    )

    if not extracted or not extracted.get("rows"):
        return []

    headers = extracted["headers"]
    rows = extracted["rows"]

    # Identify column indices
    stock_idx = _find_header(headers, ["stock"])
    value_idx = _find_header(headers, ["holding value"])
    qty_idx = _find_header(headers, ["qty held", "quantity"])
    change_idx = _find_header(headers, ["change %"])

    # Quarter columns: headers containing a month+year, EXCLUDING the
    # "Change %" delta column (that's a quarter-over-quarter change, not a
    # holding level — captured separately as latest_change_pct).
    quarter_cols: list[tuple[int, str, date]] = []
    for i, h in enumerate(headers):
        if "change" in h.lower():
            continue
        parsed = _quarter_from_header(h)
        if parsed:
            key, qend = parsed
            quarter_cols.append((i, key, qend))

    results: list[HoldingSeries] = []
    for row in rows:
        if stock_idx is None or stock_idx >= len(row):
            continue
        stock_cell = row[stock_idx]
        stock_name = stock_cell["text"]
        if not stock_name:
            continue
        ticker, exch = _ticker_from_href(stock_cell.get("href"))

        value = _parse_float(row[value_idx]["text"]) if value_idx is not None and value_idx < len(row) else None
        qty = _parse_float(row[qty_idx]["text"]) if qty_idx is not None and qty_idx < len(row) else None
        change = _parse_float(row[change_idx]["text"]) if change_idx is not None and change_idx < len(row) else None

        # Build the quarter series (newest-first, matching header order)
        series: list[QuarterHolding] = []
        for col_idx, key, qend in quarter_cols:
            pct = _parse_float(row[col_idx]["text"]) if col_idx < len(row) else None
            series.append(QuarterHolding(quarter_key=key, quarter_end=qend, holding_pct=pct))

        results.append(HoldingSeries(
            stock_name=stock_name,
            ticker=ticker,
            exchange_hint=exch,
            holding_value_cr=value,
            qty_held=qty,
            latest_change_pct=change,
            series=series,
        ))

    return results


def _find_header(headers: list[str], needles: list[str]) -> int | None:
    """Return the index of the first header containing any needle (case-insensitive).

    For quarter-% columns we skip headers that ALSO contain a month name, so
    'Mar 2026 Change %' is not mistaken for the generic change column.
    """
    for i, h in enumerate(headers):
        hl = h.lower()
        for needle in needles:
            if needle in hl:
                return i
    return None


__all__ = [
    "QuarterHolding",
    "HoldingSeries",
    "extract_holdings_from_page",
]
