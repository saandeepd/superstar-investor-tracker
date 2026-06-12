"""Config Manager - loads, saves, and exposes typed configuration.

The :class:`ConfigManager` owns a single ``config.yaml`` file. On load it
parses the YAML document into an :class:`~tracker.config.settings.AppConfig`,
applying documented defaults for any missing section or field; a missing file
yields an all-defaults configuration. On save it serializes the current
configuration back to disk. Typed accessors expose the retry policy, analysis
parameters, cadence offsets, AI config, and the validation subset so callers
never have to reach into the YAML structure directly.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import yaml

from .settings import (
    AIConfig,
    AnalysisConfig,
    AppConfig,
    CadenceConfig,
    RetryPolicy,
    ValidationConfig,
    app_config_from_dict,
    to_dict,
)

DEFAULT_CONFIG_FILENAME = "config.yaml"


class ConfigManager:
    """Loads and saves a single ``config.yaml`` and exposes typed accessors.

    The manager keeps an in-memory :class:`AppConfig` (``config``). Construct it
    with the path to the YAML file; if the file does not exist the manager
    starts from documented defaults and writes them on the first :meth:`save`.
    """

    def __init__(self, path: str | Path = DEFAULT_CONFIG_FILENAME) -> None:
        self._path = Path(path)
        self._config = AppConfig()

    @property
    def path(self) -> Path:
        """The on-disk location of the managed ``config.yaml``."""
        return self._path

    @property
    def config(self) -> AppConfig:
        """The current in-memory configuration aggregate."""
        return self._config

    @classmethod
    def load_from(cls, path: str | Path = DEFAULT_CONFIG_FILENAME) -> "ConfigManager":
        """Build a manager and immediately load configuration from ``path``."""
        manager = cls(path)
        manager.load()
        return manager

    def load(self) -> AppConfig:
        """Load configuration from disk, applying defaults for anything absent.

        A missing file is treated as an empty document, yielding an all-defaults
        :class:`AppConfig`. The loaded configuration is stored on the manager
        and also returned.
        """
        if self._path.exists():
            with self._path.open("r", encoding="utf-8") as handle:
                raw = yaml.safe_load(handle)
        else:
            raw = None
        self._config = app_config_from_dict(raw)
        return self._config

    def save(self, config: AppConfig | None = None) -> None:
        """Write configuration to disk as YAML.

        When ``config`` is provided it replaces the in-memory configuration
        first. Parent directories are created as needed.
        """
        if config is not None:
            self._config = config
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(
                to_dict(self._config),
                handle,
                default_flow_style=False,
                sort_keys=False,
            )

    def update(self, config: AppConfig) -> None:
        """Replace the in-memory configuration and persist it to disk."""
        self.save(config)

    # -- Typed accessors ---------------------------------------------------

    def retry_policy(self) -> RetryPolicy:
        """The configured Retry_Policy (max attempts, wait, backoff)."""
        return self._config.retry_policy

    def analysis_config(self) -> AnalysisConfig:
        """The configured analysis parameters (window, return threshold)."""
        return self._config.analysis

    def validation_config(self) -> ValidationConfig:
        """The full validation configuration (enabled flag plus subsets)."""
        return self._config.validation

    def cadence_config(self) -> CadenceConfig:
        """The configured publication-cadence lag offsets."""
        return self._config.cadence

    def ai_config(self) -> AIConfig:
        """The configured AI provider settings (``provider`` is ``None`` when off)."""
        return self._config.ai

    def superstar_subset(self) -> list[str]:
        """The validation subset of superstars (empty when none configured)."""
        return list(self._config.validation.superstar_subset)

    def mutual_fund_subset(self) -> list[str]:
        """The validation subset of mutual funds (empty when none configured)."""
        return list(self._config.validation.mutual_fund_subset)

    def is_validation_enabled(self) -> bool:
        """Whether validation mode is enabled in the configuration."""
        return self._config.validation.enabled

    def set_retry_policy(self, policy: RetryPolicy) -> None:
        """Override the retry policy in memory (call :meth:`save` to persist)."""
        self._config = replace(self._config, retry_policy=policy)

    def set_validation_config(self, validation: ValidationConfig) -> None:
        """Override the validation config in memory (call :meth:`save` to persist)."""
        self._config = replace(self._config, validation=validation)
