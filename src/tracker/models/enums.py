"""Core enumerations for the Superstar Investor Tracker.

These enums identify the kind of data source a record came from, the category
of superstar being collected, the action a cadence decision resolves to, and
the outcome of a persistence upsert. They are referenced throughout the
collection, scheduling, storage, and analysis layers.
"""

from __future__ import annotations

from enum import Enum


class SourceType(str, Enum):
    """The origin of a collected record.

    Inherits from ``str`` so values serialize cleanly to JSON / SQLite and can
    be compared directly against stored string values.
    """

    INDIVIDUAL = "INDIVIDUAL"
    INSTITUTIONAL = "INSTITUTIONAL"
    FII = "FII"
    BULK_BLOCK = "BULK_BLOCK"
    MUTUAL_FUND = "MUTUAL_FUND"


class SuperstarCategory(str, Enum):
    """The category of superstar whose holdings are being collected.

    Superstar holdings come in three flavours on Trendlyne. Each maps to the
    corresponding :class:`SourceType` for the records it produces.
    """

    INDIVIDUAL = "INDIVIDUAL"
    INSTITUTIONAL = "INSTITUTIONAL"
    FII = "FII"

    @property
    def source_type(self) -> SourceType:
        """The :class:`SourceType` of records produced for this category."""
        return SourceType[self.name]


class CollectionAction(str, Enum):
    """The action a :class:`~tracker.models.results.CollectionDecision` resolves to."""

    COLLECT = "COLLECT"
    SKIP_UP_TO_DATE = "SKIP_UP_TO_DATE"


class UpsertOutcome(str, Enum):
    """Whether an upsert created a new row or updated an existing one."""

    INSERTED = "INSERTED"
    UPDATED = "UPDATED"
