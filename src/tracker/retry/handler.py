"""Configurable Retry_Handler.

A thin, centralized wrapper over a backoff loop that the Scraper,
Enrichment_Service, and AI_Adapter all share. It attempts an operation up to
``max_attempts`` times, waiting ``wait_seconds * backoff_multiplier ** (n - 1)``
before each re-attempt, and reports the outcome as a :class:`RetryResult`
instead of raising past the caller so callers can record-and-continue.

Requirements: 5.1 (retry on failure), 5.2 (wait the configured interval before
each re-attempt), 5.3 (terminal failure after the maximum attempts), 5.4
(policy is user-configurable).
"""

from __future__ import annotations

import time
from typing import Callable, TypeVar

from tracker.config import RetryPolicy
from tracker.models import RetryResult

T = TypeVar("T")


class RetryHandler:
    """Re-attempts a failing operation according to a :class:`RetryPolicy`.

    The sleep function is injectable so callers (and tests) can supply a clock
    that records sleeps instead of actually blocking.
    """

    def __init__(
        self,
        policy: RetryPolicy,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if policy.max_attempts < 1:
            raise ValueError("RetryPolicy.max_attempts must be >= 1")
        self._policy = policy
        self._sleep = sleep

    @property
    def policy(self) -> RetryPolicy:
        return self._policy

    def run(self, operation: Callable[[], T], *, op_name: str) -> RetryResult[T]:
        """Attempt ``operation`` up to ``max_attempts`` times.

        Returns :meth:`RetryResult.success` carrying the value on the first
        successful attempt, or :meth:`RetryResult.terminal_failure` carrying the
        last error after all attempts fail. Never raises the operation's error
        past the caller.

        Before each re-attempt (i.e. for attempts 2..max_attempts) the handler
        waits ``wait_seconds * backoff_multiplier ** (attempt - 2)`` seconds, so
        the number of waits equals ``attempts - 1`` (Requirement 5.2).
        """
        policy = self._policy
        last_error: BaseException = RuntimeError(
            f"operation {op_name!r} produced no result"
        )

        for attempt in range(1, policy.max_attempts + 1):
            if attempt > 1:
                wait = policy.wait_seconds * (
                    policy.backoff_multiplier ** (attempt - 2)
                )
                if wait > 0:
                    self._sleep(wait)
            try:
                value = operation()
            except Exception as exc:  # noqa: BLE001 - record-and-continue by design
                last_error = exc
                continue
            return RetryResult.success(value, attempts=attempt)

        return RetryResult.terminal_failure(last_error, attempts=policy.max_attempts)


__all__ = ["RetryHandler"]
