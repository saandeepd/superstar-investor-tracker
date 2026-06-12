"""Schema_Manager - maps raw source columns to normalized records, tolerating column drift."""

from __future__ import annotations

from .manager import (
    SchemaManager,
    canonicalize_period,
    parse_date,
    parse_number,
)

__all__ = [
    "SchemaManager",
    "canonicalize_period",
    "parse_date",
    "parse_number",
]
