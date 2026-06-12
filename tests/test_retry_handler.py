"""Unit tests for the configurable Retry_Handler.

These cover the example/edge behaviors of ``RetryHandler.run``: first-attempt
success, success after some failures, terminal failure after exhausting
attempts, the number and sizes of waits under fixed and exponential policies,
and the injected-sleep contract. The universal policy property is covered
separately by the property test (task 3.2).
"""

from __future__ import annotations

import pytest

from tracker.config import RetryPolicy
from tracker.retry import RetryHandler


class _RecordingSleep:
    """Captures the durations passed to a sleep function without blocking."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def _handler(policy: RetryPolicy) -> tuple[RetryHandler, _RecordingSleep]:
    sleep = _RecordingSleep()
    return RetryHandler(policy, sleep=sleep), sleep


def test_success_on_first_attempt_does_not_wait():
    handler, sleep = _handler(RetryPolicy(max_attempts=3, wait_seconds=5.0))

    result = handler.run(lambda: 42, op_name="answer")

    assert result.is_success
    assert result.value == 42
    assert result.attempts == 1
    assert sleep.waits == []


def test_success_after_failures_counts_attempts_and_waits():
    handler, sleep = _handler(
        RetryPolicy(max_attempts=5, wait_seconds=2.0, backoff_multiplier=1.0)
    )
    calls = {"n": 0}

    def operation() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("transient")
        return "ok"

    result = handler.run(operation, op_name="flaky")

    assert result.is_success
    assert result.value == "ok"
    assert result.attempts == 3
    # Two re-attempts => two waits, fixed interval.
    assert sleep.waits == [2.0, 2.0]


def test_terminal_failure_after_max_attempts():
    handler, sleep = _handler(RetryPolicy(max_attempts=3, wait_seconds=1.0))
    boom = ValueError("always fails")

    def operation() -> int:
        raise boom

    result = handler.run(operation, op_name="doomed")

    assert not result.is_success
    assert result.error is boom
    assert result.attempts == 3
    # attempts - 1 waits.
    assert sleep.waits == [1.0, 1.0]


def test_never_raises_past_caller():
    handler, _ = _handler(RetryPolicy(max_attempts=2, wait_seconds=0.0))

    def operation() -> int:
        raise KeyError("nope")

    # Should not raise; failure is captured in the result.
    result = handler.run(operation, op_name="quiet")
    assert not result.is_success
    assert isinstance(result.error, KeyError)


def test_exponential_backoff_scales_waits():
    handler, sleep = _handler(
        RetryPolicy(max_attempts=4, wait_seconds=1.0, backoff_multiplier=2.0)
    )

    def operation() -> int:
        raise RuntimeError("fail")

    result = handler.run(operation, op_name="backoff")

    assert not result.is_success
    # waits before attempts 2,3,4 => 1*2^0, 1*2^1, 1*2^2
    assert sleep.waits == [1.0, 2.0, 4.0]


def test_single_attempt_policy_makes_one_try_no_wait():
    handler, sleep = _handler(RetryPolicy(max_attempts=1, wait_seconds=5.0))
    calls = {"n": 0}

    def operation() -> int:
        calls["n"] += 1
        raise RuntimeError("fail")

    result = handler.run(operation, op_name="once")

    assert not result.is_success
    assert result.attempts == 1
    assert calls["n"] == 1
    assert sleep.waits == []


def test_zero_wait_does_not_call_sleep():
    handler, sleep = _handler(RetryPolicy(max_attempts=3, wait_seconds=0.0))

    def operation() -> int:
        raise RuntimeError("fail")

    handler.run(operation, op_name="nowait")

    assert sleep.waits == []


def test_invalid_max_attempts_rejected():
    with pytest.raises(ValueError):
        RetryHandler(RetryPolicy(max_attempts=0))
