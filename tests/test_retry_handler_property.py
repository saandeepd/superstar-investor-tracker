"""Property-based test for the Retry_Handler (task 3.2).

**Property 8: Retry honors the configured policy**

*For any* retry policy and *any* operation that fails a chosen number of times
before succeeding or always fails, the Retry_Handler attempts the operation at
most ``max_attempts`` times, waits the configured interval before each
re-attempt (number of waits equals attempts minus one), returns success on the
first successful attempt, and reports a terminal failure if and only if all
``max_attempts`` attempts fail.

**Validates: Requirements 5.1, 5.2, 5.3, 5.4**

The example/edge behaviors (fixed vs exponential backoff sizes, single-attempt
policy, zero-wait, never-raises-past-caller) are covered by the unit tests in
``test_retry_handler.py``; this module asserts the universal policy property
across many generated policies and failure schedules.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tracker.config import RetryPolicy
from tracker.retry import RetryHandler


class _RecordingSleep:
    """Captures the durations passed to a sleep function without blocking."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


@st.composite
def _policies(draw) -> RetryPolicy:
    """Generate a valid RetryPolicy across the meaningful input space.

    ``wait_seconds`` is kept strictly positive so that every scheduled wait is
    actually recorded by the sleep callable, letting the property assert that
    the number of waits equals ``attempts - 1`` directly. (The handler's
    documented skip-when-wait<=0 behavior is exercised by the unit tests.)
    ``backoff_multiplier`` ranges over fixed (1.0) and exponential (>1.0).
    """
    max_attempts = draw(st.integers(min_value=1, max_value=8))
    wait_seconds = draw(
        st.floats(
            min_value=0.001,
            max_value=1000.0,
            allow_nan=False,
            allow_infinity=False,
        )
    )
    backoff_multiplier = draw(
        st.floats(
            min_value=1.0,
            max_value=3.0,
            allow_nan=False,
            allow_infinity=False,
        )
    )
    return RetryPolicy(
        max_attempts=max_attempts,
        wait_seconds=wait_seconds,
        backoff_multiplier=backoff_multiplier,
    )


@given(
    policy=_policies(),
    # Number of times the operation fails before it would succeed. When this is
    # >= max_attempts the operation effectively "always fails" within the budget.
    fail_count=st.integers(min_value=0, max_value=12),
)
def test_retry_honors_configured_policy(policy: RetryPolicy, fail_count: int) -> None:
    sleep = _RecordingSleep()
    handler = RetryHandler(policy, sleep=sleep)

    calls = {"n": 0}
    sentinel = object()

    def operation() -> object:
        calls["n"] += 1
        if calls["n"] <= fail_count:
            raise RuntimeError(f"transient failure #{calls['n']}")
        return sentinel

    result = handler.run(operation, op_name="prop")

    # The operation succeeds iff it would stop failing within the attempt budget.
    expected_success = fail_count < policy.max_attempts
    expected_attempts = fail_count + 1 if expected_success else policy.max_attempts

    # Attempts at most max_attempts (Requirement 5.1), and exactly the count
    # implied by the failure schedule.
    assert result.attempts <= policy.max_attempts
    assert result.attempts == expected_attempts
    assert calls["n"] == expected_attempts

    # Terminal failure iff and only iff all max_attempts attempts fail
    # (Requirements 5.1, 5.3).
    assert result.is_success == expected_success

    if expected_success:
        # Returns success on the first successful attempt.
        assert result.value is sentinel
        assert result.error is None
    else:
        # Reports a terminal failure carrying the last error.
        assert result.value is None
        assert isinstance(result.error, RuntimeError)
        assert result.attempts == policy.max_attempts

    # Waits the configured interval before each re-attempt: number of waits
    # equals attempts - 1 (Requirement 5.2).
    assert len(sleep.waits) == expected_attempts - 1

    # Each wait is the configured interval scaled by the backoff multiplier.
    expected_waits = [
        policy.wait_seconds * (policy.backoff_multiplier ** i)
        for i in range(expected_attempts - 1)
    ]
    assert sleep.waits == pytest.approx(expected_waits)
