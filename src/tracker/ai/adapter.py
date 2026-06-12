"""AI_Adapter - pluggable interface for optional external AI analysis.

The AI capability is strictly optional (Requirement 12). The rest of the system
must keep working whether or not a provider is configured, so this module is
built around three pieces:

- :class:`AIAnalysisRequest` / :class:`AIAnalysisResult` - the plain
  request/response value objects exchanged with a provider. The request carries
  the prompt and the stock-data context to reason over; the result carries the
  analysis content together with an ``ok`` flag and a human-readable message.
- :class:`AIAdapter` - the :class:`~typing.Protocol` every adapter satisfies:
  a single ``analyze(request) -> result`` method.
- :class:`NullAIAdapter` - the adapter used when no provider is configured. It
  reports "AI not configured" and **never raises into core flows**
  (Requirement 12.2), so non-AI features are unaffected.
- :class:`RetryingAIAdapter` - the concrete adapter used when
  ``AIConfig.provider`` is set. It routes the provider call through the shared
  :class:`~tracker.retry.RetryHandler` and converts a terminal failure into a
  failed (but non-raising) result, leaving stored data unchanged
  (Requirements 12.4, 12.5).

:func:`create_ai_adapter` is the factory: it returns a :class:`NullAIAdapter`
unless ``AIConfig.provider`` is set, in which case it builds a
:class:`RetryingAIAdapter` wired through the Retry_Handler.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable

from tracker.config import AIConfig
from tracker.models import RetryResult
from tracker.retry import RetryHandler

#: Message reported when no AI provider is configured (Requirement 12.2).
NOT_CONFIGURED_MESSAGE = "AI not configured"


@dataclass
class AIAnalysisRequest:
    """Input handed to an AI provider for analysis.

    ``prompt`` is the natural-language instruction/question; ``context`` carries
    the structured stock data (holdings, deals, computed analytics, etc.) the
    provider should reason over; ``analysis_type`` optionally labels the kind of
    analysis requested so a provider can branch on it.
    """

    prompt: str
    context: dict[str, Any] = field(default_factory=dict)
    analysis_type: str | None = None


@dataclass
class AIAnalysisResult:
    """Output returned from an AI analysis attempt.

    ``ok`` indicates whether usable analysis was produced; ``content`` carries
    the analysis text (empty when not ``ok``); ``message`` is a human-readable
    status such as the not-configured notice or a failure reason. Construct via
    the classmethods so the flag/message stay consistent.
    """

    ok: bool
    content: str = ""
    message: str = ""

    @classmethod
    def success(cls, content: str, message: str = "ok") -> "AIAnalysisResult":
        return cls(ok=True, content=content, message=message)

    @classmethod
    def not_configured(cls) -> "AIAnalysisResult":
        """Result reported by :class:`NullAIAdapter` (Requirement 12.2)."""
        return cls(ok=False, content="", message=NOT_CONFIGURED_MESSAGE)

    @classmethod
    def failure(cls, message: str) -> "AIAnalysisResult":
        """Result reported when a configured provider fails (Requirement 12.5)."""
        return cls(ok=False, content="", message=message)


@runtime_checkable
class AIAdapter(Protocol):
    """Interface every AI adapter implements.

    A single method that turns a request into a result and never raises into the
    caller's core flow.
    """

    def analyze(self, payload: AIAnalysisRequest) -> AIAnalysisResult: ...


class NullAIAdapter:
    """Adapter used when no provider is configured (Requirement 12.2).

    Reports "AI not configured" for every request and never raises, so non-AI
    features remain fully available.
    """

    def analyze(self, payload: AIAnalysisRequest) -> AIAnalysisResult:
        return AIAnalysisResult.not_configured()


#: A provider call: turns a request into a result (may raise; the adapter
#: routes it through the Retry_Handler and isolates failures).
ProviderCall = Callable[[AIAnalysisRequest], AIAnalysisResult]


class RetryingAIAdapter:
    """Concrete adapter that routes provider calls through the Retry_Handler.

    The actual provider invocation is supplied as ``provider_call`` so this
    adapter stays independent of any specific SDK. Each call is run via the
    shared :class:`~tracker.retry.RetryHandler`; on a terminal failure the
    adapter returns a failed (non-raising) result and leaves stored data
    untouched (Requirements 12.4, 12.5).
    """

    def __init__(
        self,
        provider_call: ProviderCall,
        retry_handler: RetryHandler,
        *,
        provider_name: str,
    ) -> None:
        self._provider_call = provider_call
        self._retry = retry_handler
        self._provider_name = provider_name

    @property
    def provider_name(self) -> str:
        return self._provider_name

    def analyze(self, payload: AIAnalysisRequest) -> AIAnalysisResult:
        result: RetryResult[AIAnalysisResult] = self._retry.run(
            lambda: self._provider_call(payload),
            op_name=f"ai.analyze[{self._provider_name}]",
        )
        if result.is_success:
            return result.value  # type: ignore[return-value]
        error = result.error
        reason = f"{type(error).__name__}: {error}" if error is not None else "unknown error"
        return AIAnalysisResult.failure(
            f"AI provider {self._provider_name!r} failed after "
            f"{result.attempts} attempt(s): {reason}"
        )


def create_ai_adapter(
    ai_config: AIConfig,
    retry_handler: RetryHandler,
    *,
    provider_call: ProviderCall | None = None,
) -> AIAdapter:
    """Build the appropriate :class:`AIAdapter` for the given configuration.

    Returns a :class:`NullAIAdapter` when ``ai_config.provider`` is ``None`` so
    AI is cleanly disabled. When a provider is configured, returns a
    :class:`RetryingAIAdapter` that routes calls through ``retry_handler``.

    A concrete adapter needs a ``provider_call`` to invoke; if a provider is
    configured but no call is supplied, a :class:`ValueError` is raised at
    construction time (a configuration error surfaced to the API wiring, not a
    core-flow path).
    """
    if ai_config.provider is None:
        return NullAIAdapter()
    if provider_call is None:
        raise ValueError(
            f"AIConfig.provider is set to {ai_config.provider!r} but no "
            "provider_call was supplied to construct a concrete adapter"
        )
    return RetryingAIAdapter(
        provider_call,
        retry_handler,
        provider_name=ai_config.provider,
    )


__all__ = [
    "AIAnalysisRequest",
    "AIAnalysisResult",
    "AIAdapter",
    "NullAIAdapter",
    "RetryingAIAdapter",
    "ProviderCall",
    "create_ai_adapter",
    "NOT_CONFIGURED_MESSAGE",
]
