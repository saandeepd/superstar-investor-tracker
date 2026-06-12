"""Typed configuration dataclasses for the Superstar Investor Tracker.

All tunable behavior lives in a single ``config.yaml`` so the system is
reproducible across machines. Each dataclass below maps to one section of that
file and carries documented defaults drawn from the design's "Config Manager"
section:

- :class:`RetryPolicy` - how failed network/scrape/AI operations are re-attempted.
- :class:`AnalysisConfig` - the holding window and positive-return threshold the
  analytics use.
- :class:`ValidationConfig` - the optional limited subset of superstars / mutual
  funds collected in validation mode.
- :class:`CadenceConfig` - the publication-cadence offsets the scheduler uses
  (re-exported from :mod:`tracker.config.cadence`).
- :class:`AIConfig` - the optional pluggable AI provider.

:class:`AppConfig` is the top-level aggregate that the
:class:`~tracker.config.manager.ConfigManager` loads from and saves to disk.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import time
from typing import Any

from .cadence import CadenceConfig


@dataclass
class RetryPolicy:
    """How the Retry_Handler re-attempts a failed operation (Requirement 5.4).

    ``backoff_multiplier`` of ``1.0`` keeps a fixed interval between attempts;
    a value greater than ``1.0`` produces exponential backoff.
    """

    max_attempts: int = 3
    wait_seconds: float = 5.0
    backoff_multiplier: float = 1.0


@dataclass
class AnalysisConfig:
    """Parameters that define the success-rate analytics (Requirement 10).

    ``positive_return_threshold`` is expressed as a fraction (e.g. ``0.10`` for
    +10%); ``holding_window_days`` is the window over which a pick's return is
    measured.
    """

    holding_window_days: int = 365
    positive_return_threshold: float = 0.0


@dataclass
class ValidationConfig:
    """The optional limited validation subset (Requirements 14.1, 14.2).

    When ``enabled`` is true, a Collection_Run restricts collection to the
    superstars / mutual funds named in these subsets.
    """

    enabled: bool = False
    superstar_subset: list[str] = field(default_factory=list)
    mutual_fund_subset: list[str] = field(default_factory=list)


@dataclass
class AIConfig:
    """The optional pluggable AI provider (Requirement 12).

    ``provider`` of ``None`` means AI is disabled and all non-AI functionality
    works without error. ``options`` carries provider-specific settings.
    """

    provider: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class AppConfig:
    """Top-level configuration aggregate persisted to ``config.yaml``.

    Each field corresponds to one section of the YAML document. The nested
    dataclasses default to their documented defaults, so an empty or missing
    config file yields a fully-defaulted configuration.
    """

    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    validation: ValidationConfig = field(default_factory=ValidationConfig)
    cadence: CadenceConfig = field(default_factory=CadenceConfig)
    ai: AIConfig = field(default_factory=AIConfig)


def to_dict(config: Any) -> Any:
    """Recursively convert a (possibly nested) dataclass into plain data.

    Produces only dicts, lists, and scalars (with :class:`datetime.time` values
    rendered as ISO strings) so the result is safe to hand to a YAML serializer.
    Non-dataclass values are returned unchanged.
    """
    if is_dataclass(config) and not isinstance(config, type):
        return {f.name: to_dict(getattr(config, f.name)) for f in fields(config)}
    if isinstance(config, time):
        return config.isoformat()
    if isinstance(config, list):
        return [to_dict(item) for item in config]
    if isinstance(config, dict):
        return {key: to_dict(value) for key, value in config.items()}
    return config


def _coerce(cls: type, name: str, value: Any) -> Any:
    """Coerce a raw YAML scalar into the type a dataclass field expects.

    Currently this just turns an ISO time string back into a
    :class:`datetime.time` for fields that default to one (e.g. the cadence
    ``market_close``); other values are passed through unchanged.
    """
    if isinstance(value, str):
        for f in fields(cls):
            if f.name == name and isinstance(f.default, time):
                return time.fromisoformat(value)
    return value


def _section_from_dict(cls: type, data: Any) -> Any:
    """Build a leaf (non-nested) dataclass section from a mapping.

    Unknown keys are ignored and absent keys fall back to the dataclass
    default / default_factory, so a partial or older config file still loads
    cleanly. A ``None`` value yields an all-defaults instance.
    """
    if data is None:
        return cls()
    if not isinstance(data, dict):
        raise TypeError(
            f"Expected a mapping to build {cls.__name__}, got {type(data).__name__}"
        )
    valid = {f.name for f in fields(cls)}
    kwargs = {
        key: _coerce(cls, key, value)
        for key, value in data.items()
        if key in valid
    }
    return cls(**kwargs)


def app_config_from_dict(data: dict[str, Any] | None) -> AppConfig:
    """Construct an :class:`AppConfig` from a parsed YAML mapping.

    A ``None`` or empty mapping yields an :class:`AppConfig` with every section
    at its documented default. Each known section is built explicitly so the
    nested dataclass shapes are preserved regardless of how annotations are
    evaluated at runtime.
    """
    data = data or {}
    if not isinstance(data, dict):
        raise TypeError(
            f"Expected a mapping to build AppConfig, got {type(data).__name__}"
        )
    return AppConfig(
        retry_policy=_section_from_dict(RetryPolicy, data.get("retry_policy")),
        analysis=_section_from_dict(AnalysisConfig, data.get("analysis")),
        validation=_section_from_dict(ValidationConfig, data.get("validation")),
        cadence=_section_from_dict(CadenceConfig, data.get("cadence")),
        ai=_section_from_dict(AIConfig, data.get("ai")),
    )
