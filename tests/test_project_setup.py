"""Smoke tests confirming the project layout and test framework are wired up."""

from __future__ import annotations

import importlib

from hypothesis import settings


def test_tracker_package_importable():
    module = importlib.import_module("tracker")
    assert module.__version__ == "0.1.0"


def test_design_subpackages_importable():
    for name in (
        "config",
        "retry",
        "store",
        "schema",
        "scheduler",
        "scraper",
        "enrichment",
        "analysis",
        "ai",
        "api",
    ):
        importlib.import_module(f"tracker.{name}")


def test_hypothesis_profile_runs_at_least_100_examples():
    assert settings().max_examples >= 100


def test_entry_point_importable():
    main_module = importlib.import_module("tracker.__main__")
    assert callable(main_module.main)
