"""Schema_Manager core-field normalization.

The :class:`SchemaManager` maps a scraped :class:`~tracker.models.RawRecord`
(whose ``columns`` preserve original source-column names) onto the small set of
*core normalized fields* the analytics depend on
(:class:`~tracker.models.NormalizedRecord`).

Source tables on Trendlyne name the same logical field in many different ways
("Stock" vs "Company" vs "Symbol", "Quarter" vs "Period", ...) and rename them
over time, so each logical core field is resolved from an **ordered list of
candidate column-name aliases**, per source type. The first alias that matches
a present column wins. Column-name matching is tolerant of case, spacing, and
punctuation differences (``"Stock Name"``, ``"stock_name"`` and ``"STOCKNAME"``
all match the same alias).

Per source type the core fields are:

* Holdings (``INDIVIDUAL`` / ``INSTITUTIONAL`` / ``FII``): ``entity``,
  ``stock_id``, ``reporting_period``.
* Bulk/block deals (``BULK_BLOCK``): ``stock_id``, ``entity``, ``deal_type``,
  ``quantity``, ``price``, ``deal_date`` (deals are point-in-time events and
  carry no reporting period).
* Mutual fund holdings (``MUTUAL_FUND``): fund name (``entity``), ``stock_id``,
  holding-change, ``reporting_period``. ``NormalizedRecord`` has no dedicated
  holding-change core field, so the holding-change value is preserved by name
  in ``extra_columns`` alongside every other source column.

This module implements *only* core-field normalization (task 5.1). The
seen-columns registry and explicit missing-value markers (task 5.2) build on the
``extra_columns`` passthrough established here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime

from tracker.models import NormalizedRecord, RawRecord, ReportingPeriod, SourceType

# --- Per-source ordered candidate column-name aliases -----------------------
#
# Each list is consulted in order; the first alias that resolves to a present
# source column supplies the value for that core field. Aliases are compared
# using `_canonical_name`, so they need not match the source spelling exactly.

_STOCK_ID_ALIASES = [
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
]

_PERIOD_ALIASES = [
    "reporting period",
    "reporting_period",
    "quarter",
    "qtr",
    "period",
    "month",
    "as on",
    "as on date",
    "for the period",
]

# Holdings entity: superstar / investor name.
_HOLDING_ENTITY_ALIASES = [
    "investor",
    "investor name",
    "superstar",
    "name",
    "entity",
    "holder",
    "holder name",
]

# Mutual fund entity: fund / scheme name.
_FUND_ENTITY_ALIASES = [
    "fund",
    "fund name",
    "mutual fund",
    "scheme",
    "scheme name",
    "amc",
    "name",
    "entity",
]

# Bulk/block deal entity: the transacting client.
_DEAL_ENTITY_ALIASES = [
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
]

_DEAL_TYPE_ALIASES = [
    "deal type",
    "type",
    "transaction type",
    "buy/sell",
    "buy / sell",
    "b/s",
    "action",
    "trade type",
]

_QUANTITY_ALIASES = [
    "quantity",
    "qty",
    "traded quantity",
    "traded qty",
    "qty traded",
    "quantity traded",
    "no of shares",
    "no. of shares",
    "number of shares",
    "shares",
    "volume",
]

_PRICE_ALIASES = [
    "price",
    "trade price",
    "traded price",
    "deal price",
    "avg price",
    "average price",
    "weighted avg price",
    "wap",
]

_DEAL_DATE_ALIASES = [
    "deal date",
    "date",
    "trade date",
    "transaction date",
]

_HOLDING_CHANGE_ALIASES = [
    "holding change",
    "change in holding",
    "change in shares",
    "net change",
    "mom change",
    "change",
    "change %",
    "change in pct",
]

# Source-type -> {core field name: ordered alias list}. Only the fields a
# source type actually carries are present.
_HOLDING_SOURCES = (SourceType.INDIVIDUAL, SourceType.INSTITUTIONAL, SourceType.FII)

_ALIASES: dict[SourceType, dict[str, list[str]]] = {
    **{
        source: {
            "entity": _HOLDING_ENTITY_ALIASES,
            "stock_id": _STOCK_ID_ALIASES,
            "reporting_period": _PERIOD_ALIASES,
        }
        for source in _HOLDING_SOURCES
    },
    SourceType.BULK_BLOCK: {
        "entity": _DEAL_ENTITY_ALIASES,
        "stock_id": _STOCK_ID_ALIASES,
        "deal_type": _DEAL_TYPE_ALIASES,
        "quantity": _QUANTITY_ALIASES,
        "price": _PRICE_ALIASES,
        "deal_date": _DEAL_DATE_ALIASES,
    },
    SourceType.MUTUAL_FUND: {
        "entity": _FUND_ENTITY_ALIASES,
        "stock_id": _STOCK_ID_ALIASES,
        "holding_change": _HOLDING_CHANGE_ALIASES,
        "reporting_period": _PERIOD_ALIASES,
    },
}

# Date formats accepted when parsing deal dates, most-specific first.
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%d-%b-%Y",
    "%d-%B-%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d %b, %Y",
    "%d %B, %Y",
    "%Y/%m/%d",
)

_MONTH_NAMES = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def _canonical_name(name: str) -> str:
    """Reduce a column name to a comparison key (lowercase, alphanumerics only)."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _clean(value: str | None) -> str | None:
    """Strip a raw cell value; treat empty / dash-only cells as missing."""
    if value is None:
        return None
    stripped = value.strip()
    if stripped == "" or stripped in {"-", "--", "—", "N/A", "n/a", "NA"}:
        return None
    return stripped


def parse_number(value: str | None) -> float | None:
    """Parse a numeric cell (quantity / price) into a float, or ``None``.

    Tolerates thousands separators, currency symbols (``₹``, ``Rs``, ``$``),
    percent signs, surrounding whitespace, and accounting-style negatives in
    parentheses, e.g. ``"(1,200)"`` -> ``-1200.0``.
    """
    cleaned = _clean(value)
    if cleaned is None:
        return None

    negative = False
    text = cleaned
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]

    # Drop currency words/symbols, percent signs, commas, and spaces.
    text = re.sub(r"(?i)\brs\.?\b", "", text)
    text = text.replace("₹", "").replace("$", "").replace(",", "")
    text = text.replace("%", "").strip()

    match = re.search(r"[-+]?\d*\.?\d+", text)
    if match is None:
        return None
    try:
        number = float(match.group())
    except ValueError:
        return None
    return -number if negative else number


def parse_date(value: str | None) -> date | None:
    """Parse a deal-date cell into a :class:`datetime.date`, or ``None``."""
    cleaned = _clean(value)
    if cleaned is None:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def canonicalize_period(value: str | None) -> str | None:
    """Normalize a reporting-period cell to a canonical key when possible.

    Returns ``"YYYY-Qn"`` for quarters and ``"YYYY-MM"`` for months when the
    value can be recognized, otherwise the cleaned raw value (never discarded),
    or ``None`` when the cell is empty.
    """
    cleaned = _clean(value)
    if cleaned is None:
        return None

    # Already canonical (e.g. "2024-Q1" or "2024-03").
    try:
        return ReportingPeriod.parse(cleaned).key
    except ValueError:
        pass

    lowered = cleaned.lower()

    # Quarter forms: "Q1 2024", "Q1-2024", "Q1 FY2024", "2024 Q1".
    quarter_match = re.search(r"q([1-4])\D*(\d{4})", lowered) or re.search(
        r"(\d{4})\D*q([1-4])", lowered
    )
    if quarter_match:
        groups = quarter_match.groups()
        if quarter_match.re.pattern.startswith("q"):
            quarter, year = int(groups[0]), int(groups[1])
        else:
            year, quarter = int(groups[0]), int(groups[1])
        return ReportingPeriod.quarterly(year, quarter).key

    # Month-name forms: "Mar 2024", "March 2024".
    month_name_match = re.search(r"([a-z]+)\.?\s+(\d{4})", lowered)
    if month_name_match:
        month = _MONTH_NAMES.get(month_name_match.group(1))
        if month is not None:
            return ReportingPeriod.monthly(int(month_name_match.group(2)), month).key

    # Numeric month forms: "2024-3", "03/2024", "2024 3".
    numeric_match = re.search(r"(\d{4})\D+(\d{1,2})", lowered)
    if numeric_match and 1 <= int(numeric_match.group(2)) <= 12:
        return ReportingPeriod.monthly(
            int(numeric_match.group(1)), int(numeric_match.group(2))
        ).key
    numeric_match = re.search(r"(\d{1,2})\D+(\d{4})", lowered)
    if numeric_match and 1 <= int(numeric_match.group(1)) <= 12:
        return ReportingPeriod.monthly(
            int(numeric_match.group(2)), int(numeric_match.group(1))
        ).key

    # Unrecognized but present: preserve the raw value rather than drop it.
    return cleaned


class SchemaManager:
    """Maps raw source columns onto normalized core fields, tolerating drift.

    Column resolution is driven by per-source ordered alias lists, so the same
    logical field is found regardless of how a given Trendlyne table happens to
    spell its header in a particular run.

    The manager also keeps an in-memory **seen-columns registry** per source
    (:meth:`register_columns`). Once a source column has been observed, it is
    remembered; if a later record omits it, :meth:`apply_missing_markers`
    re-inserts the column with an explicit ``None`` missing-value marker so the
    stored record always accounts for every column ever seen for that source
    (Requirement 7.2), keyed by its original source name (Requirement 7.3) and
    never discarding any column (Requirement 7.1).

    The registry mirrors what the ``SOURCE_COLUMNS`` table persists durably; the
    in-memory copy is the authoritative source of truth for marker insertion
    within a process and can be rehydrated from that table on startup.
    """

    def __init__(self) -> None:
        # source -> original column names seen so far, in first-seen order.
        # A list (plus a canonical-key set for de-duplication) preserves the
        # exact original spelling required by Requirement 7.3.
        self._seen_columns: dict[SourceType, list[str]] = {}
        self._seen_keys: dict[SourceType, set[str]] = {}

    def register_columns(self, source: SourceType, names: Iterable[str]) -> None:
        """Record ``names`` as columns seen for ``source``.

        Names are remembered with their original spelling and in first-seen
        order. Re-registering a column that canonicalizes to one already seen is
        a no-op (the first-seen spelling is retained), so case/spacing/
        punctuation variants of the same header do not create duplicate
        registry entries.
        """
        seen = self._seen_columns.setdefault(source, [])
        keys = self._seen_keys.setdefault(source, set())
        for name in names:
            key = _canonical_name(name)
            if key in keys:
                continue
            keys.add(key)
            seen.append(name)

    def seen_columns(self, source: SourceType) -> list[str]:
        """Return the columns seen so far for ``source`` (first-seen order)."""
        return list(self._seen_columns.get(source, []))

    def apply_missing_markers(
        self, source: SourceType, columns: dict[str, str | None]
    ) -> dict[str, str | None]:
        """Ensure every previously-seen column for ``source`` is present.

        Returns a new mapping containing every entry of ``columns`` unchanged
        (no column is discarded — Requirement 7.1), followed by an explicit
        ``None`` missing-value marker for each previously-seen column of
        ``source`` that is absent from ``columns`` (Requirement 7.2). Previously
        seen columns are matched by their canonical key so a present column is
        not duplicated by a differently-cased registry entry; the original
        registered name is used for any marker that is inserted (Requirement
        7.3). The input mapping is not mutated.
        """
        result: dict[str, str | None] = dict(columns)
        present_keys = {_canonical_name(name) for name in columns}
        for seen_name in self._seen_columns.get(source, []):
            if _canonical_name(seen_name) not in present_keys:
                result[seen_name] = None
        return result

    def normalize(self, raw: RawRecord) -> NormalizedRecord:
        """Map a :class:`RawRecord` onto a :class:`NormalizedRecord`.

        Resolves the core fields appropriate to ``raw.source`` from its
        candidate aliases, parses numeric and date fields for deals, and passes
        every source column through to ``extra_columns`` (keyed by original
        name) so nothing is discarded.
        """
        aliases = _ALIASES.get(raw.source)
        if aliases is None:
            raise ValueError(f"Unsupported source type for normalization: {raw.source!r}")

        # Build a tolerant lookup: canonical column name -> raw value.
        # First occurrence wins when two columns canonicalize to the same key.
        lookup: dict[str, str | None] = {}
        for name, value in raw.columns.items():
            key = _canonical_name(name)
            if key not in lookup:
                lookup[key] = value

        # Entity is carried explicitly on the RawRecord; fall back to aliases
        # only when it is blank.
        entity = (raw.entity or "").strip()
        if not entity:
            entity = self._resolve(lookup, aliases["entity"]) or ""

        stock_id = self._resolve(lookup, aliases["stock_id"]) or ""

        reporting_period: str | None = None
        if "reporting_period" in aliases:
            reporting_period = canonicalize_period(
                self._resolve_raw(lookup, aliases["reporting_period"])
            )

        deal_type = quantity = price = deal_date = None
        if raw.source is SourceType.BULK_BLOCK:
            deal_type = self._resolve(lookup, aliases["deal_type"])
            quantity = parse_number(self._resolve_raw(lookup, aliases["quantity"]))
            price = parse_number(self._resolve_raw(lookup, aliases["price"]))
            deal_date = parse_date(self._resolve_raw(lookup, aliases["deal_date"]))

        # Flexible passthrough: every source column preserved by name
        # (Requirement 7.1, 7.3). The columns of this record are registered in
        # the per-source seen-columns registry, then explicit None missing-value
        # markers are inserted for any previously-seen column absent from this
        # record (Requirement 7.2). Markers are purely additive: a record that
        # introduces new columns simply grows the registry.
        self.register_columns(raw.source, raw.columns.keys())
        extra_columns = self.apply_missing_markers(raw.source, dict(raw.columns))

        return NormalizedRecord(
            source=raw.source,
            entity=entity,
            stock_id=stock_id,
            reporting_period=reporting_period,
            deal_type=deal_type,
            quantity=quantity,
            price=price,
            deal_date=deal_date,
            extra_columns=extra_columns,
            scraped_at=raw.scraped_at,
        )

    @staticmethod
    def _resolve_raw(lookup: dict[str, str | None], aliases: list[str]) -> str | None:
        """Return the raw (unstripped) value for the first alias whose column
        holds a non-empty value, or ``None`` when no alias resolves."""
        for alias in aliases:
            key = _canonical_name(alias)
            if key in lookup and _clean(lookup[key]) is not None:
                return lookup[key]
        return None

    @staticmethod
    def _resolve(lookup: dict[str, str | None], aliases: list[str]) -> str | None:
        """Like :meth:`_resolve_raw` but returns the cleaned (stripped) value."""
        for alias in aliases:
            key = _canonical_name(alias)
            if key in lookup:
                cleaned = _clean(lookup[key])
                if cleaned is not None:
                    return cleaned
        return None
