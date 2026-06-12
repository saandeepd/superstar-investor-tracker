"""Pure, browser-free parsing for the Scraper's hybrid extraction strategy.

Trendlyne grids are hydrated by JSON/XHR responses; when that payload is not
directly usable the rendered DOM table is the fallback. Both shapes are turned
into :class:`~tracker.models.RawRecord` rows here, in *pure* functions that do
not require a live browser or network. Keeping extraction pure means the live
:class:`~tracker.scraper.trendlyne.TrendlyneScraper` only has to fetch bytes,
and the same logic can be exercised offline against saved fixtures.

Every produced ``RawRecord`` preserves the original source-column names exactly
(in column order) so the Schema_Manager can register and normalize them
faithfully (Requirements 1.4, 7.1, 7.3). Cell values are coerced to ``str`` (or
``None`` for empty cells) to match :class:`RawRecord`'s ``columns`` shape.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Iterable

from tracker.models import RawRecord, SourceType

# Keys under which Trendlyne-style payloads commonly nest the row collection.
_ROW_CONTAINER_KEYS = (
    "data",
    "rows",
    "records",
    "tableData",
    "table_data",
    "body",
    "results",
    "items",
    "tableBody",
)

# Keys under which a column/header descriptor list is commonly found.
_COLUMN_CONTAINER_KEYS = (
    "columns",
    "headers",
    "header",
    "cols",
    "columnNames",
    "column_names",
    "fields",
)

# Keys under which a column descriptor object exposes its display name.
_COLUMN_NAME_KEYS = ("title", "name", "label", "field", "header", "data", "key")


def canonical_column_name(name: str) -> str:
    """Reduce a column name to a comparison key (lowercase, alphanumerics only).

    Mirrors the Schema_Manager's column-name canonicalization so the scraper and
    the normalizer agree on which header is, e.g., the stock or the transacting
    entity regardless of case, spacing, or punctuation (``"Client Name"``,
    ``"client_name"`` and ``"CLIENTNAME"`` all canonicalize identically).
    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def resolve_column_value(
    columns: "OrderedDict[str, str | None] | dict[str, str | None]",
    aliases: Iterable[str],
) -> str | None:
    """Return the cleaned value of the first column matching an alias.

    ``aliases`` is an ordered set of candidate column names; the first alias
    whose (canonicalized) name is present in ``columns`` with a non-empty value
    wins. Returns ``None`` when no alias resolves to a value. Matching is
    tolerant of case/spacing/punctuation via :func:`canonical_column_name`.
    """
    lookup: dict[str, str | None] = {}
    for name, value in columns.items():
        key = canonical_column_name(str(name))
        if key not in lookup:
            lookup[key] = value
    for alias in aliases:
        value = lookup.get(canonical_column_name(alias))
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return None


def _stringify(value: Any) -> str | None:
    """Coerce a raw JSON/DOM cell value to ``str`` or ``None``.

    ``None`` and empty strings become ``None``; scalars are stringified; nested
    structures are JSON-encoded so the raw value is preserved rather than lost.
    """
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped != "" else None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


def _column_name(column: Any, index: int) -> str:
    """Resolve a column descriptor (string or object) to its display name."""
    if isinstance(column, str):
        name = column.strip()
        return name if name else f"column_{index}"
    if isinstance(column, dict):
        for key in _COLUMN_NAME_KEYS:
            candidate = column.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return f"column_{index}"


def _columns_from_descriptor(descriptor: Any) -> list[str] | None:
    """Build an ordered column-name list from a header/columns descriptor."""
    if not isinstance(descriptor, list) or not descriptor:
        return None
    return [_column_name(col, idx) for idx, col in enumerate(descriptor)]


def _ordered_from_mapping(row: dict[str, Any]) -> "OrderedDict[str, str | None]":
    """Build an ordered column map from a row keyed by column name."""
    columns: "OrderedDict[str, str | None]" = OrderedDict()
    for key, value in row.items():
        columns[str(key)] = _stringify(value)
    return columns


def _ordered_from_sequence(
    names: list[str], values: list[Any]
) -> "OrderedDict[str, str | None]":
    """Pair a positional row with its column names, padding/extending as needed."""
    columns: "OrderedDict[str, str | None]" = OrderedDict()
    for index, value in enumerate(values):
        name = names[index] if index < len(names) else f"column_{index}"
        columns[name] = _stringify(value)
    # Preserve any trailing header names with no corresponding cell as missing.
    for index in range(len(values), len(names)):
        columns.setdefault(names[index], None)
    return columns


def _find_row_container(payload: dict[str, Any]) -> list[Any] | None:
    """Locate the list of rows inside a payload dict, searching known keys."""
    for key in _ROW_CONTAINER_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            return value
    # A nested single-object wrapper (e.g. {"body": {...rows...}}) is searched
    # one level deep so common Trendlyne envelopes still resolve.
    for value in payload.values():
        if isinstance(value, dict):
            nested = _find_row_container(value)
            if nested is not None:
                return nested
    return None


def _find_columns(payload: dict[str, Any]) -> list[str] | None:
    """Locate an ordered column-name list inside a payload dict, if present."""
    for key in _COLUMN_CONTAINER_KEYS:
        if key in payload:
            columns = _columns_from_descriptor(payload[key])
            if columns:
                return columns
    return None


def _rows_to_column_maps(
    rows: list[Any], columns: list[str] | None
) -> list["OrderedDict[str, str | None]"]:
    """Convert a list of JSON rows (dicts or positional lists) to column maps."""
    result: list["OrderedDict[str, str | None]"] = []
    for row in rows:
        if isinstance(row, dict):
            result.append(_ordered_from_mapping(row))
        elif isinstance(row, (list, tuple)):
            names = columns if columns is not None else []
            result.append(_ordered_from_sequence(list(names), list(row)))
        # Scalars / unexpected row shapes are skipped: there is no column
        # structure to preserve for them.
    return result


def column_maps_from_json(payload: Any) -> list["OrderedDict[str, str | None]"]:
    """Extract ordered column maps from a parsed JSON grid payload.

    Handles the common Trendlyne-style shapes:

    * a top-level list of row objects (``[{col: val, ...}, ...]``);
    * a wrapper object containing a ``data``/``rows``/``records``/... list of
      row objects;
    * a wrapper object pairing a ``columns``/``headers`` descriptor with a list
      of positional rows (``{"columns": [...], "data": [[...], ...]}``).

    Returns an empty list when no row structure can be recognized, so the caller
    can fall back to DOM extraction.
    """
    if payload is None:
        return []
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            return []

    if isinstance(payload, list):
        return _rows_to_column_maps(payload, None)

    if isinstance(payload, dict):
        columns = _find_columns(payload)
        rows = _find_row_container(payload)
        if rows is not None:
            return _rows_to_column_maps(rows, columns)

    return []


def records_from_json(
    payload: Any,
    *,
    source: SourceType,
    entity: str,
    scraped_at: datetime | None = None,
) -> list[RawRecord]:
    """Build :class:`RawRecord` rows from a parsed JSON grid payload.

    One record is produced per recognized row, each tagged with ``source`` and
    ``entity`` and preserving the original source-column names.
    """
    column_maps = column_maps_from_json(payload)
    return [
        RawRecord(
            source=source,
            entity=entity,
            columns=columns,
            scraped_at=scraped_at,
        )
        for columns in column_maps
        if columns  # skip empty rows that carry no columns
    ]


class _TableExtractor(HTMLParser):
    """Collects every HTML ``<table>`` as ``{headers, rows}`` from raw markup.

    Header cells (``<th>``) and data cells (``<td>``) are tracked per row; a row
    composed entirely of header cells is treated as the table's header row. Text
    from nested inline tags inside a cell is concatenated, so cell content such
    as ``<td><a>TCS</a></td>`` yields ``"TCS"``.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[dict[str, Any]] = []
        self._table_depth = 0
        self._current_rows: list[tuple[bool, list[str]]] = []
        self._in_row = False
        self._row_cells: list[str] = []
        self._row_all_header = True
        self._row_has_cells = False
        self._in_cell = False
        self._cell_is_header = False
        self._cell_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:  # noqa: ARG002
        if tag == "table":
            if self._table_depth == 0:
                self._current_rows = []
            self._table_depth += 1
        elif tag == "tr" and self._table_depth > 0:
            self._start_row()
        elif tag in ("td", "th") and self._in_row:
            self._start_cell(is_header=(tag == "th"))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._in_cell:
            self._end_cell()
        elif tag == "tr" and self._in_row:
            self._end_row()
        elif tag == "table" and self._table_depth > 0:
            self._table_depth -= 1
            if self._table_depth == 0:
                self._finish_table()

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_parts.append(data)

    def _start_row(self) -> None:
        self._in_row = True
        self._row_cells = []
        self._row_all_header = True
        self._row_has_cells = False

    def _start_cell(self, *, is_header: bool) -> None:
        self._in_cell = True
        self._cell_is_header = is_header
        self._cell_parts = []

    def _end_cell(self) -> None:
        text = "".join(self._cell_parts)
        # Collapse internal whitespace so wrapped markup yields clean values.
        text = " ".join(text.split())
        self._row_cells.append(text)
        self._row_has_cells = True
        if not self._cell_is_header:
            self._row_all_header = False
        self._in_cell = False
        self._cell_parts = []

    def _end_row(self) -> None:
        if self._row_has_cells:
            self._current_rows.append((self._row_all_header, list(self._row_cells)))
        self._in_row = False

    def _finish_table(self) -> None:
        headers: list[str] = []
        data_rows: list[list[str]] = []
        for is_header, cells in self._current_rows:
            if is_header and not headers:
                headers = cells
            else:
                data_rows.append(cells)
        self.tables.append({"headers": headers, "rows": data_rows})
        self._current_rows = []


def _table_to_column_maps(table: dict[str, Any]) -> list["OrderedDict[str, str | None]"]:
    """Convert one extracted table into ordered column maps."""
    headers: list[str] = list(table.get("headers") or [])
    rows: list[list[str]] = table.get("rows") or []
    column_maps: list["OrderedDict[str, str | None]"] = []
    for cells in rows:
        columns: "OrderedDict[str, str | None]" = OrderedDict()
        for index, cell in enumerate(cells):
            name = headers[index] if index < len(headers) else f"column_{index}"
            value = cell.strip() if isinstance(cell, str) else cell
            columns[name] = value if value else None
        # Header columns with no corresponding cell are preserved as missing.
        for index in range(len(cells), len(headers)):
            columns.setdefault(headers[index], None)
        column_maps.append(columns)
    return column_maps


def column_maps_from_html(html: str) -> list["OrderedDict[str, str | None]"]:
    """Extract ordered column maps from rendered HTML, using the richest table.

    All ``<table>`` elements are parsed; the one with the most data rows is
    chosen (Trendlyne pages contain layout tables alongside the grid). Returns
    an empty list when no table with data rows is found.
    """
    if not html:
        return []
    extractor = _TableExtractor()
    extractor.feed(html)
    tables = [t for t in extractor.tables if t.get("rows")]
    if not tables:
        return []
    best = max(tables, key=lambda t: len(t["rows"]))
    return _table_to_column_maps(best)


def records_from_html(
    html: str,
    *,
    source: SourceType,
    entity: str,
    scraped_at: datetime | None = None,
) -> list[RawRecord]:
    """Build :class:`RawRecord` rows from rendered HTML (DOM fallback).

    One record is produced per data row of the richest table, each tagged with
    ``source`` and ``entity`` and preserving the original column header names.
    """
    column_maps = column_maps_from_html(html)
    return [
        RawRecord(
            source=source,
            entity=entity,
            columns=columns,
            scraped_at=scraped_at,
        )
        for columns in column_maps
        if columns
    ]


__all__ = [
    "column_maps_from_json",
    "column_maps_from_html",
    "records_from_json",
    "records_from_html",
    "canonical_column_name",
    "resolve_column_value",
]
