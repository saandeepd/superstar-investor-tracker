"""Shared pytest configuration and Hypothesis profiles.

Registers a default Hypothesis profile that runs a minimum of 100 examples
per property (per the design's testing strategy) and selects it for the test
session. A `ci` profile with more examples is also available via
`HYPOTHESIS_PROFILE=ci`.
"""

from __future__ import annotations

import os

from hypothesis import HealthCheck, settings

settings.register_profile(
    "default",
    max_examples=100,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile(
    "ci",
    max_examples=500,
    suppress_health_check=[HealthCheck.too_slow],
)

settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))
