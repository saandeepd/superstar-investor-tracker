"""Core domain models for the Superstar Investor Tracker.

This package collects the enums, value objects, and result/outcome types that
the rest of the system shares: source/category enums, raw and normalized
records, reporting periods, the cadence decision, the retry result, the upsert
outcome, and the analysis result types. Importing from ``tracker.models`` gives
a single, stable surface for these shapes.
"""

from __future__ import annotations

from .enums import (
    CollectionAction,
    SourceType,
    SuperstarCategory,
    UpsertOutcome,
)
from .records import NormalizedRecord, RawRecord, ReportingPeriod
from .results import (
    CombinationEntry,
    CombinationResult,
    CollectionDecision,
    IndustryCount,
    IndustryFocusResult,
    RetryResult,
    SuccessRateResult,
)

__all__ = [
    # enums
    "SourceType",
    "SuperstarCategory",
    "CollectionAction",
    "UpsertOutcome",
    # records / value objects
    "RawRecord",
    "NormalizedRecord",
    "ReportingPeriod",
    # results / outcomes
    "CollectionDecision",
    "RetryResult",
    "IndustryCount",
    "IndustryFocusResult",
    "SuccessRateResult",
    "CombinationEntry",
    "CombinationResult",
]
