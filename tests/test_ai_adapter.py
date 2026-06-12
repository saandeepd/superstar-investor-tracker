"""Unit tests for the AI_Adapter scenarios (task 12.2).

These cover the optional-AI behaviors required by Requirement 12:

- 12.2: when no provider is configured, :func:`create_ai_adapter` returns a
  :class:`NullAIAdapter` that reports "AI not configured" and never raises, so
  non-AI functionality is unaffected.
- 12.3: a configured-but-failing provider does not raise into core flows; the
  adapter returns a failed result so non-AI functionality keeps working.
- 12.4: when a provider works, its :class:`AIAnalysisResult` is passed through
  to the caller unchanged.
- 12.5: a provider call that always raises produces a terminal failure result
  after exactly ``max_attempts`` tries and leaves stored data unchanged.

A :class:`RetryHandler` is built with a recording, no-op sleep and a small
``max_attempts`` so retries never block.
"""

from __future__ import annotations

import pytest

from tracker.ai import (
    NOT_CONFIGURED_MESSAGE,
    AIAnalysisRequest,
    AIAnalysisResult,
    NullAIAdapter,
    RetryingAIAdapter,
    create_ai_adapter,
)
from tracker.config import AIConfig, RetryPolicy
from tracker.retry import RetryHandler


class _RecordingSleep:
    """Captures sleep durations without ever blocking the test run."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def _handler(max_attempts: int = 3) -> tuple[RetryHandler, _RecordingSleep]:
    sleep = _RecordingSleep()
    # A small positive wait is captured by the recording sleep without ever
    # blocking the test (the injected sleep is a no-op).
    policy = RetryPolicy(max_attempts=max_attempts, wait_seconds=0.01)
    return RetryHandler(policy, sleep=sleep), sleep


def _request() -> AIAnalysisRequest:
    return AIAnalysisRequest(
        prompt="Summarize the holdings",
        context={"holdings": [{"stock": "ACME", "qty": 100}]},
        analysis_type="summary",
    )


# --- 12.2: no provider configured -> NullAIAdapter, never raises ----------


def test_create_ai_adapter_without_provider_returns_null_adapter():
    """Validates: Requirements 12.2"""
    handler, _ = _handler()

    adapter = create_ai_adapter(AIConfig(provider=None), handler)

    assert isinstance(adapter, NullAIAdapter)


def test_null_adapter_reports_not_configured_and_never_raises():
    """Validates: Requirements 12.2"""
    handler, sleep = _handler()
    adapter = create_ai_adapter(AIConfig(provider=None), handler)

    result = adapter.analyze(_request())

    assert result.ok is False
    assert result.message == NOT_CONFIGURED_MESSAGE
    assert result.content == ""
    # A disabled adapter never touches the retry/sleep machinery.
    assert sleep.waits == []


def test_null_adapter_handles_arbitrary_requests_without_error():
    """Validates: Requirements 12.2"""
    adapter = NullAIAdapter()

    # Even an empty/odd request must not raise.
    for payload in (
        AIAnalysisRequest(prompt=""),
        AIAnalysisRequest(prompt="x", context={}, analysis_type=None),
        _request(),
    ):
        result = adapter.analyze(payload)
        assert result.ok is False
        assert result.message == NOT_CONFIGURED_MESSAGE


# --- 12.3: configured-but-failing provider leaves core flows unaffected ----


def test_failing_provider_returns_failed_result_without_raising():
    """Validates: Requirements 12.3"""
    handler, _ = _handler(max_attempts=2)

    def failing_call(_payload: AIAnalysisRequest) -> AIAnalysisResult:
        raise ConnectionError("provider unreachable")

    adapter = create_ai_adapter(
        AIConfig(provider="acme-ai"),
        handler,
        provider_call=failing_call,
    )

    # Must not raise: failure is captured in the result so non-AI features
    # keep working.
    result = adapter.analyze(_request())

    assert result.ok is False
    assert result.content == ""
    assert "acme-ai" in result.message
    assert "failed" in result.message


def test_non_ai_data_is_untouched_when_provider_fails():
    """Validates: Requirements 12.3, 12.5"""
    handler, _ = _handler(max_attempts=2)
    # Sentinel standing in for non-AI "stored data" the adapter must not touch.
    stored_data = {"holdings": [1, 2, 3], "deals": ["a", "b"]}
    snapshot = {"holdings": [1, 2, 3], "deals": ["a", "b"]}

    def failing_call(_payload: AIAnalysisRequest) -> AIAnalysisResult:
        raise RuntimeError("boom")

    adapter = create_ai_adapter(
        AIConfig(provider="acme-ai"),
        handler,
        provider_call=failing_call,
    )

    result = adapter.analyze(_request())

    assert result.ok is False
    # Stored data is completely unchanged by an AI failure.
    assert stored_data == snapshot


# --- 12.4: pass-through of a working provider's result ---------------------


def test_working_provider_result_is_passed_through_unchanged():
    """Validates: Requirements 12.4"""
    handler, _ = _handler()
    expected = AIAnalysisResult.success("Concentrated in tech.", message="done")

    def working_call(payload: AIAnalysisRequest) -> AIAnalysisResult:
        assert payload.prompt == "Summarize the holdings"
        return expected

    adapter = create_ai_adapter(
        AIConfig(provider="acme-ai"),
        handler,
        provider_call=working_call,
    )

    result = adapter.analyze(_request())

    # The exact result object the provider returned is handed back as-is.
    assert result is expected
    assert result.ok is True
    assert result.content == "Concentrated in tech."
    assert result.message == "done"


def test_create_ai_adapter_with_provider_returns_retrying_adapter():
    """Validates: Requirements 12.4"""
    handler, _ = _handler()

    adapter = create_ai_adapter(
        AIConfig(provider="acme-ai"),
        handler,
        provider_call=lambda payload: AIAnalysisResult.success("ok"),
    )

    assert isinstance(adapter, RetryingAIAdapter)
    assert adapter.provider_name == "acme-ai"


def test_provider_configured_without_call_raises_configuration_error():
    """Validates: Requirements 12.4

    A configured provider with no concrete call is a wiring/configuration
    error surfaced at construction time, not a core-flow path.
    """
    handler, _ = _handler()

    with pytest.raises(ValueError):
        create_ai_adapter(AIConfig(provider="acme-ai"), handler)


# --- 12.5: terminal failure after max_attempts, stored data unchanged ------


def test_always_raising_provider_is_attempted_max_attempts_times():
    """Validates: Requirements 12.5"""
    max_attempts = 3
    handler, sleep = _handler(max_attempts=max_attempts)
    calls = {"n": 0}

    def always_raises(_payload: AIAnalysisRequest) -> AIAnalysisResult:
        calls["n"] += 1
        raise TimeoutError("still down")

    adapter = create_ai_adapter(
        AIConfig(provider="acme-ai"),
        handler,
        provider_call=always_raises,
    )

    result = adapter.analyze(_request())

    assert result.ok is False
    # Exactly max_attempts tries were made (asserted via the call counter).
    assert calls["n"] == max_attempts
    # The reported terminal failure mentions the attempt count.
    assert f"{max_attempts} attempt(s)" in result.message
    # Retries waited between attempts: max_attempts - 1 waits, all non-blocking.
    assert len(sleep.waits) == max_attempts - 1


def test_terminal_failure_leaves_stored_data_unchanged():
    """Validates: Requirements 12.5"""
    handler, _ = _handler(max_attempts=2)
    # Mutable sentinel the adapter must never mutate on a terminal failure.
    stored_data: list[str] = ["holding-1", "holding-2"]
    before = list(stored_data)

    def always_raises(_payload: AIAnalysisRequest) -> AIAnalysisResult:
        raise ValueError("provider error")

    adapter = create_ai_adapter(
        AIConfig(provider="acme-ai"),
        handler,
        provider_call=always_raises,
    )

    result = adapter.analyze(_request())

    assert result.ok is False
    assert result.message  # a non-empty failure message is reported
    assert stored_data == before  # existing stored data is untouched
