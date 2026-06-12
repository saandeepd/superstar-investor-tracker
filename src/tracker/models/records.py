"""Record and reporting-period value objects.

``RawRecord`` is what the Scraper emits per row, preserving original source
column names. ``NormalizedRecord`` is the Schema_Manager's output: a small set
of core normalized fields the analytics depend on, plus a flexible
``extra_columns`` map so new source columns are never discarded.
``ReportingPeriod`` is a structured quarter/month value with a canonical key.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime

from .enums import SourceType


@dataclass(frozen=True)
class ReportingPeriod:
    """The calendar period a holding or fund record applies to.

    A period is either quarterly (``quarter`` set, 1-4) or monthly (``month``
    set, 1-12); exactly one of the two must be provided. The canonical
    :attr:`key` is ``"2024-Q1"`` for quarters and ``"2024-03"`` for months,
    matching the string stored in :attr:`NormalizedRecord.reporting_period`.
    """

    year: int
    quarter: int | None = None
    month: int | None = None

    def __post_init__(self) -> None:
        if (self.quarter is None) == (self.month is None):
            raise ValueError(
                "ReportingPeriod requires exactly one of `quarter` or `month`."
            )
        if self.quarter is not None and not 1 <= self.quarter <= 4:
            raise ValueError(f"quarter must be in 1..4, got {self.quarter}")
        if self.month is not None and not 1 <= self.month <= 12:
            raise ValueError(f"month must be in 1..12, got {self.month}")

    @classmethod
    def quarterly(cls, year: int, quarter: int) -> "ReportingPeriod":
        """Build a quarterly period, e.g. ``ReportingPeriod.quarterly(2024, 1)``."""
        return cls(year=year, quarter=quarter)

    @classmethod
    def monthly(cls, year: int, month: int) -> "ReportingPeriod":
        """Build a monthly period, e.g. ``ReportingPeriod.monthly(2024, 3)``."""
        return cls(year=year, month=month)

    @classmethod
    def parse(cls, key: str) -> "ReportingPeriod":
        """Parse a canonical key (``"2024-Q1"`` or ``"2024-03"``)."""
        quarter_match = re.fullmatch(r"(\d{4})-Q([1-4])", key)
        if quarter_match:
            return cls.quarterly(int(quarter_match.group(1)), int(quarter_match.group(2)))
        month_match = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", key)
        if month_match:
            return cls.monthly(int(month_match.group(1)), int(month_match.group(2)))
        raise ValueError(f"Unrecognized reporting-period key: {key!r}")

    @property
    def is_quarterly(self) -> bool:
        return self.quarter is not None

    @property
    def key(self) -> str:
        """Canonical string form used as the stored reporting-period value."""
        if self.quarter is not None:
            return f"{self.year}-Q{self.quarter}"
        return f"{self.year}-{self.month:02d}"

    def __str__(self) -> str:
        return self.key


@dataclass
class RawRecord:
    """A single scraped row with source column names preserved.

    ``columns`` maps each original source-column name to its raw string value
    (or ``None`` when the cell is empty), in the order the columns appeared, so
    the Schema_Manager can normalize and register them faithfully.
    """

    source: SourceType
    entity: str
    columns: "OrderedDict[str, str | None]" = field(default_factory=OrderedDict)
    scraped_at: datetime | None = None


@dataclass
class NormalizedRecord:
    """A schema-normalized record ready for persistence.

    Holds the core normalized fields the analytics depend on plus a flexible
    ``extra_columns`` map (original source-column name -> raw value) so new or
    renamed source columns are never lost. Deal-only fields are ``None`` for
    holdings and mutual-fund records; ``reporting_period`` is ``None`` for deals.
    """

    source: SourceType
    entity: str
    stock_id: str
    reporting_period: str | None = None
    # deal-only fields
    deal_type: str | None = None
    quantity: float | None = None
    price: float | None = None
    deal_date: date | None = None
    # flexible storage
    extra_columns: dict[str, str | None] = field(default_factory=dict)
    scraped_at: datetime | None = None
