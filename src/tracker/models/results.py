"""Result and outcome value objects.

These types carry the decisions and computed outputs produced by the
deterministic components: the Collection_Scheduler's cadence decision, the
Retry_Handler's success/terminal-failure result, and the Analysis_Engine's
industry-focus, success-rate, and combination results. They are plain data
holders so they are trivial to construct in tests and serialize for the API.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Generic, TypeVar

from .enums import CollectionAction

T = TypeVar("T")


@dataclass(frozen=True)
class CollectionDecision:
    """Whether a source should be collected, with an explanatory reason.

    Construct via :meth:`collect` or :meth:`skip_up_to_date` rather than
    directly so the action and reason stay consistent.
    """

    action: CollectionAction
    reason: str

    @classmethod
    def collect(cls, reason: str) -> "CollectionDecision":
        return cls(action=CollectionAction.COLLECT, reason=reason)

    @classmethod
    def skip_up_to_date(cls, reason: str) -> "CollectionDecision":
        return cls(action=CollectionAction.SKIP_UP_TO_DATE, reason=reason)

    @property
    def should_collect(self) -> bool:
        return self.action is CollectionAction.COLLECT


@dataclass(frozen=True)
class RetryResult(Generic[T]):
    """Outcome of a retried operation.

    Either a success carrying ``value`` or a terminal failure carrying
    ``error``. ``attempts`` records how many times the operation was tried.
    Build via :meth:`success` or :meth:`terminal_failure`.
    """

    ok: bool
    value: T | None = None
    error: BaseException | None = None
    attempts: int = 0

    @classmethod
    def success(cls, value: T, attempts: int = 1) -> "RetryResult[T]":
        return cls(ok=True, value=value, error=None, attempts=attempts)

    @classmethod
    def terminal_failure(
        cls, error: BaseException, attempts: int = 0
    ) -> "RetryResult[T]":
        return cls(ok=False, value=None, error=error, attempts=attempts)

    @property
    def is_success(self) -> bool:
        return self.ok

    def unwrap(self) -> T:
        """Return the success value, or raise the terminal error."""
        if self.ok:
            return self.value  # type: ignore[return-value]
        raise self.error if self.error is not None else RuntimeError(
            "RetryResult terminal failure with no error recorded"
        )


@dataclass(frozen=True)
class IndustryCount:
    """A single ``(industry, count)`` pair in an industry-focus result."""

    industry: str
    count: int


@dataclass
class IndustryFocusResult:
    """Industry-focus aggregation output.

    ``counts`` lists per-industry holding counts (stocks with unknown industry
    grouped under ``"Unknown"``). When no holdings pass the filter, ``counts``
    is empty and ``message`` explains why.
    """

    counts: list[IndustryCount] = field(default_factory=list)
    reporting_period: str | None = None
    message: str | None = None

    @property
    def total(self) -> int:
        """Total holdings counted across all industries."""
        return sum(c.count for c in self.counts)


@dataclass
class SuccessRateResult:
    """Investor success-rate output.

    ``success_rate`` is a percentage in ``[0, 100]`` when there is at least one
    evaluable pick, or ``None`` ("no evaluable picks") otherwise. The threshold
    and holding window used are reported alongside the rate.
    """

    superstar: str
    success_rate: float | None
    evaluable_count: int
    excluded_count: int
    success_count: int
    positive_return_threshold: float
    holding_window_days: int
    message: str | None = None


@dataclass
class CombinationEntry:
    """A single evaluated combination of superstars."""

    superstars: list[str]
    common_pick_count: int
    evaluable_count: int
    success_count: int
    success_rate: float | None


@dataclass
class CombinationResult:
    """Combination-analysis output, ranked by success rate descending.

    ``combinations`` are ordered by ``success_rate`` in non-increasing order;
    each has a ``common_pick_count`` at least the configured minimum. The
    threshold, holding window, and any minimum-common-picks filter are
    reported for transparency.
    """

    combinations: list[CombinationEntry] = field(default_factory=list)
    min_common_picks: int | None = None
    positive_return_threshold: float = 0.0
    holding_window_days: int = 365
    message: str | None = None
