"""Property test for the Data_Store completion-timestamp round-trip (task 4.4).

**Property 7: Completion timestamp round-trips**

*For any* source and completion timestamp, recording the completion and then
reading the most recent completion for that source returns the recorded
timestamp.

**Validates: Requirements 4.4**

Strategy
--------
We generate a :class:`~tracker.models.SourceType` and a completion timestamp,
record it via :meth:`DataStore.record_completion`, then read it back with
:meth:`DataStore.last_completion` and assert equality.

The ``COLLECTION_STATE.completed_at`` column is a naive SQLAlchemy ``DateTime``
(no ``timezone=True``), so SQLite stores and returns *naive* datetimes. To keep
the round-trip exact we generate naive datetimes (``timezones=st.none()``);
this reflects the column's actual stored behaviour. We also cover the
"record twice returns the latest" case both as a property (a sequence of writes
for the same source) and as a focused example test.

A fresh on-disk SQLite database is created *inside the test body* per example
(via :class:`tempfile.TemporaryDirectory`, not a function-scoped fixture) so
Hypothesis does not trip the function-scoped-fixture health check.
"""

from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from tracker.models import SourceType
from tracker.store import DataStore

_SOURCES = st.sampled_from(list(SourceType))

# Naive datetimes only (no tzinfo) — the COLLECTION_STATE.completed_at column is
# a naive DateTime, so SQLite returns naive values and an exact round-trip
# requires naive inputs.
_NAIVE_DATETIMES = st.datetimes(timezones=st.none())

_PERIOD_KEYS = st.one_of(st.none(), st.sampled_from(["2024-Q1", "2024-Q2", "2024-03"]))


@settings(deadline=None)
@given(source=_SOURCES, period_key=_PERIOD_KEYS, ts=_NAIVE_DATETIMES)
def test_completion_timestamp_round_trips(source, period_key, ts):
    """Property 7: recording a completion then reading it returns the same ts."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))

        store.record_completion(source, period_key, ts)
        read_back = store.last_completion(source)

        assert read_back == ts


@settings(deadline=None)
@given(
    source=_SOURCES,
    timestamps=st.lists(_NAIVE_DATETIMES, min_size=1, max_size=8),
)
def test_recording_twice_returns_latest(source, timestamps):
    """Property 7 (latest-write-wins): the most recent recorded ts is returned."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))

        for ts in timestamps:
            store.record_completion(source, None, ts)

        # last_completion returns the timestamp of the most recent write.
        assert store.last_completion(source) == timestamps[-1]


def test_last_completion_is_none_when_unrecorded():
    """Example: no completion recorded for a source returns None (4.4)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))
        assert store.last_completion(SourceType.INDIVIDUAL) is None


def test_completions_are_isolated_per_source():
    """Example: each source round-trips its own completion timestamp (4.4)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))

        ts_individual = datetime(2024, 4, 11, 9, 30, 0)
        ts_fii = datetime(2024, 4, 12, 18, 0, 0)

        store.record_completion(SourceType.INDIVIDUAL, "2024-Q1", ts_individual)
        store.record_completion(SourceType.FII, "2024-Q1", ts_fii)

        assert store.last_completion(SourceType.INDIVIDUAL) == ts_individual
        assert store.last_completion(SourceType.FII) == ts_fii
