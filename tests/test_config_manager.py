"""Unit tests for the Config Manager (task 2.2).

These cover the example/edge behaviors of :class:`ConfigManager` and the
typed configuration dataclasses:

- the documented default values for each config section;
- round-tripping a configuration through ``save`` then ``load`` to a
  ``tmp_path`` ``config.yaml`` yields an equal configuration;
- overriding the retry policy persists and reloads;
- overriding the validation subset persists and reloads;
- a missing config file yields an all-defaults configuration;
- a partial / unknown-key YAML document loads cleanly, using defaults for
  any absent sections and ignoring keys the dataclasses do not know.

Validates: Requirements 5.4, 14.1
"""

from __future__ import annotations

import yaml

from tracker.config import (
    AIConfig,
    AnalysisConfig,
    AppConfig,
    CadenceConfig,
    ConfigManager,
    RetryPolicy,
    ValidationConfig,
)


def _config_path(tmp_path) -> str:
    return str(tmp_path / "config.yaml")


# -- Documented defaults ---------------------------------------------------


def test_retry_policy_defaults():
    policy = RetryPolicy()
    assert policy.max_attempts == 3
    assert policy.wait_seconds == 5.0
    assert policy.backoff_multiplier == 1.0


def test_analysis_config_defaults():
    analysis = AnalysisConfig()
    assert analysis.holding_window_days == 365
    assert analysis.positive_return_threshold == 0.0


def test_validation_config_defaults():
    validation = ValidationConfig()
    assert validation.enabled is False
    assert validation.superstar_subset == []
    assert validation.mutual_fund_subset == []


def test_cadence_config_defaults():
    cadence = CadenceConfig()
    assert cadence.superstar_holdings_lag_days == 11
    assert cadence.mutual_fund_lag_days == 11


def test_ai_config_defaults():
    ai = AIConfig()
    assert ai.provider is None
    assert ai.options == {}


def test_app_config_aggregates_section_defaults():
    config = AppConfig()
    assert config.retry_policy == RetryPolicy()
    assert config.analysis == AnalysisConfig()
    assert config.validation == ValidationConfig()
    assert config.cadence == CadenceConfig()
    assert config.ai == AIConfig()


# -- Round-trip load/save --------------------------------------------------


def test_round_trip_defaults(tmp_path):
    """Saving the default config and loading it back yields an equal config."""
    manager = ConfigManager(_config_path(tmp_path))
    manager.save(AppConfig())

    reloaded = ConfigManager.load_from(_config_path(tmp_path))

    assert reloaded.config == AppConfig()


def test_round_trip_fully_populated_config(tmp_path):
    """A fully customized config survives a save/load round-trip unchanged."""
    original = AppConfig(
        retry_policy=RetryPolicy(max_attempts=7, wait_seconds=1.5, backoff_multiplier=2.0),
        analysis=AnalysisConfig(holding_window_days=180, positive_return_threshold=0.1),
        validation=ValidationConfig(
            enabled=True,
            superstar_subset=["Rakesh", "Dolly"],
            mutual_fund_subset=["Fund A", "Fund B"],
        ),
        cadence=CadenceConfig(superstar_holdings_lag_days=14, mutual_fund_lag_days=9),
        ai=AIConfig(provider="openai", options={"model": "gpt-4o", "temperature": 0.2}),
    )
    manager = ConfigManager(_config_path(tmp_path))
    manager.save(original)

    reloaded = ConfigManager.load_from(_config_path(tmp_path)).config

    assert reloaded == original


def test_save_creates_parent_directories(tmp_path):
    """Saving into a not-yet-existing directory creates it."""
    nested = tmp_path / "nested" / "dir" / "config.yaml"
    manager = ConfigManager(str(nested))

    manager.save(AppConfig())

    assert nested.exists()


# -- Overriding the retry policy ------------------------------------------


def test_override_retry_policy_persists_and_reloads(tmp_path):
    manager = ConfigManager(_config_path(tmp_path))
    manager.set_retry_policy(
        RetryPolicy(max_attempts=10, wait_seconds=0.5, backoff_multiplier=3.0)
    )
    manager.save()

    reloaded = ConfigManager.load_from(_config_path(tmp_path))

    policy = reloaded.retry_policy()
    assert policy.max_attempts == 10
    assert policy.wait_seconds == 0.5
    assert policy.backoff_multiplier == 3.0
    # Other sections remain at their defaults.
    assert reloaded.analysis_config() == AnalysisConfig()
    assert reloaded.validation_config() == ValidationConfig()


# -- Overriding the validation subset -------------------------------------


def test_override_validation_subset_persists_and_reloads(tmp_path):
    manager = ConfigManager(_config_path(tmp_path))
    manager.set_validation_config(
        ValidationConfig(
            enabled=True,
            superstar_subset=["Vijay Kedia", "Ashish Kacholia"],
            mutual_fund_subset=["HDFC Flexi Cap"],
        )
    )
    manager.save()

    reloaded = ConfigManager.load_from(_config_path(tmp_path))

    assert reloaded.is_validation_enabled() is True
    assert reloaded.superstar_subset() == ["Vijay Kedia", "Ashish Kacholia"]
    assert reloaded.mutual_fund_subset() == ["HDFC Flexi Cap"]
    assert reloaded.validation_config() == ValidationConfig(
        enabled=True,
        superstar_subset=["Vijay Kedia", "Ashish Kacholia"],
        mutual_fund_subset=["HDFC Flexi Cap"],
    )


def test_subset_accessors_return_independent_copies(tmp_path):
    """Mutating the list returned by a subset accessor must not alter config."""
    manager = ConfigManager(_config_path(tmp_path))
    manager.set_validation_config(
        ValidationConfig(enabled=True, superstar_subset=["A"])
    )

    returned = manager.superstar_subset()
    returned.append("B")

    assert manager.superstar_subset() == ["A"]


# -- Missing file / partial documents -------------------------------------


def test_missing_file_yields_all_defaults(tmp_path):
    manager = ConfigManager.load_from(_config_path(tmp_path))

    assert manager.config == AppConfig()


def test_partial_yaml_fills_absent_sections_with_defaults(tmp_path):
    """A YAML doc with only some sections leaves the rest at defaults."""
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "retry_policy": {"max_attempts": 9},
                "validation": {"enabled": True, "superstar_subset": ["Solo"]},
            }
        ),
        encoding="utf-8",
    )

    manager = ConfigManager.load_from(str(path))

    # Specified fields are applied; unspecified fields in those sections default.
    assert manager.retry_policy().max_attempts == 9
    assert manager.retry_policy().wait_seconds == 5.0
    assert manager.is_validation_enabled() is True
    assert manager.superstar_subset() == ["Solo"]
    assert manager.mutual_fund_subset() == []
    # Entirely absent sections fall back to defaults.
    assert manager.analysis_config() == AnalysisConfig()
    assert manager.cadence_config() == CadenceConfig()
    assert manager.ai_config() == AIConfig()


def test_unknown_keys_are_ignored(tmp_path):
    """Unknown top-level and per-section keys load cleanly and are dropped."""
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "retry_policy": {"max_attempts": 4, "unknown_field": "ignored"},
                "totally_unknown_section": {"foo": "bar"},
            }
        ),
        encoding="utf-8",
    )

    manager = ConfigManager.load_from(str(path))

    assert manager.retry_policy().max_attempts == 4
    assert not hasattr(manager.retry_policy(), "unknown_field")
    assert manager.config.analysis == AnalysisConfig()


def test_empty_yaml_document_yields_all_defaults(tmp_path):
    """An empty (whitespace-only) config file parses to an all-defaults config."""
    path = tmp_path / "config.yaml"
    path.write_text("", encoding="utf-8")

    manager = ConfigManager.load_from(str(path))

    assert manager.config == AppConfig()
