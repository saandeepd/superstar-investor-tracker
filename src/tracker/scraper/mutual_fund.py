"""Structured extraction of mutual fund monthly holdings from stock-centric pages.

The MF monthly view at Trendlyne shows which mutual funds hold a given stock,
with columns for AUM, shares held, and month-over-month changes. This module
extracts that data from a Playwright page already navigated to the URL:
  /equity/monthly-mutual-fund-share-holding/{id}/{TICKER}/latest/{slug}/

The table layout (verified live):
    [MF] [<Month-Year>] [<Month-Year>] ... [AUM (Cr)] [AUM %] [Shares Held] [Month Change] [Month Change %] ...

Output is a list of :class:`MFHoldingRow` — one per fund holding the stock.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class MFHoldingRow:
    """A single mutual fund's monthly holding of a stock."""

    fund_name: str
    stock_id: str  # the stock this page is about (passed from URL context)
    ticker: str | None  # from the URL
    month: str  # canonical "2026-05" extracted from the table headers
    aum_cr: float | None
    aum_pct: float | None
    shares_held: float | None
    month_change_pct: float | None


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


_MONTHS = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "may": "05", "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}

# Pattern for month-year headers like "May-2026", "Apr-2026", "May 2026"
_MONTH_YEAR_RE = re.compile(
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[- ](\d{4})",
    re.IGNORECASE,
)


def _month_from_header(header: str) -> str | None:
    """Parse a column header like 'May-2026' -> '2026-05'."""
    m = _MONTH_YEAR_RE.search(header)
    if not m:
        return None
    mon = _MONTHS[m.group(1).lower()]
    year = m.group(2)
    return f"{year}-{mon}"


def _find_header_idx(headers: list[str], needles: list[str]) -> int | None:
    """Find the first header index containing any needle (case-insensitive)."""
    for i, h in enumerate(headers):
        hl = h.lower()
        for needle in needles:
            if needle in hl:
                return i
    return None


def extract_mf_holdings_from_page(
    page, stock_id: str, ticker: str | None
) -> list[MFHoldingRow]:
    """Extract MF holdings from a stock-centric monthly MF page (already navigated).

    ``page`` is a Playwright Page (or stub with an ``evaluate`` method).
    ``stock_id`` and ``ticker`` come from the URL context.
    """
    extracted = page.evaluate(
        """() => {
            const tables = Array.from(document.querySelectorAll('table'));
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
                return cells.map(td => td.textContent.trim());
            });
            return { headers, rows };
        }"""
    )

    if not extracted or not extracted.get("rows"):
        return []

    headers: list[str] = extracted["headers"]
    rows: list[list[str]] = extracted["rows"]

    # Determine the latest month from the headers (first month-year header found)
    month: str | None = None
    for h in headers:
        parsed = _month_from_header(h)
        if parsed:
            month = parsed
            break  # first (latest) month header

    if month is None:
        return []

    # Locate key columns by header name
    aum_cr_idx = _find_header_idx(headers, ["aum (cr)", "aum(cr)", "aum cr"])
    aum_pct_idx = _find_header_idx(headers, ["aum %", "aum%"])
    shares_idx = _find_header_idx(headers, ["shares held"])
    month_change_pct_idx = _find_header_idx(headers, ["month change %", "month change%"])

    results: list[MFHoldingRow] = []
    for row in rows:
        if not row:
            continue
        fund_name = row[0].strip()
        if not fund_name:
            continue

        aum_cr = _parse_float(row[aum_cr_idx]) if aum_cr_idx is not None and aum_cr_idx < len(row) else None
        aum_pct = _parse_float(row[aum_pct_idx]) if aum_pct_idx is not None and aum_pct_idx < len(row) else None
        shares_held = _parse_float(row[shares_idx]) if shares_idx is not None and shares_idx < len(row) else None
        month_change_pct = _parse_float(row[month_change_pct_idx]) if month_change_pct_idx is not None and month_change_pct_idx < len(row) else None

        results.append(MFHoldingRow(
            fund_name=fund_name,
            stock_id=stock_id,
            ticker=ticker,
            month=month,
            aum_cr=aum_cr,
            aum_pct=aum_pct,
            shares_held=shares_held,
            month_change_pct=month_change_pct,
        ))

    return results


__all__ = [
    "MFHoldingRow",
    "extract_mf_holdings_from_page",
]
