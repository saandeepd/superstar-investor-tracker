"""Config Manager - typed configuration loaded from a single config.yaml.

Importing from ``tracker.config`` gives the configuration dataclasses
(:class:`RetryPolicy`, :class:`AnalysisConfig`, :class:`ValidationConfig`,
:class:`CadenceConfig`, :class:`AIConfig`, and the :class:`AppConfig`
aggregate) together with the :class:`ConfigManager` that loads and saves the
single ``config.yaml`` and exposes typed accessors.
"""

from __future__ import annotations

from .cadence import CadenceConfig
from .manager import DEFAULT_CONFIG_FILENAME, ConfigManager
from .settings import (
    AIConfig,
    AnalysisConfig,
    AppConfig,
    RetryPolicy,
    ValidationConfig,
    app_config_from_dict,
    to_dict,
)

__all__ = [
    "ConfigManager",
    "DEFAULT_CONFIG_FILENAME",
    "AppConfig",
    "RetryPolicy",
    "AnalysisConfig",
    "ValidationConfig",
    "CadenceConfig",
    "AIConfig",
    "app_config_from_dict",
    "to_dict",
]
