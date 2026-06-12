"""AI_Adapter - pluggable interface for optional external AI analysis providers.

Importing from ``tracker.ai`` gives the adapter protocol and value objects
(:class:`AIAdapter`, :class:`AIAnalysisRequest`, :class:`AIAnalysisResult`),
the :class:`NullAIAdapter` used when no provider is configured, the concrete
:class:`RetryingAIAdapter`, and the :func:`create_ai_adapter` factory.
"""

from __future__ import annotations

from .adapter import (
    NOT_CONFIGURED_MESSAGE,
    AIAdapter,
    AIAnalysisRequest,
    AIAnalysisResult,
    NullAIAdapter,
    ProviderCall,
    RetryingAIAdapter,
    create_ai_adapter,
)

__all__ = [
    "AIAdapter",
    "AIAnalysisRequest",
    "AIAnalysisResult",
    "NullAIAdapter",
    "RetryingAIAdapter",
    "ProviderCall",
    "create_ai_adapter",
    "NOT_CONFIGURED_MESSAGE",
]
