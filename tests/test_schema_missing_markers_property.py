"""Property-based test for SchemaManager missing-value markers (task 5.5).

Feature: superstar-investor-tracker, Property 3: Absent previously-seen columns
get a missing-value marker.

*For any* set of previously-seen columns for a source and *any* subsequently
extracted record, every previously-seen column is present in the stored record,
with an explicit missing-value marker (``None``) for each column absent from the
new record, regardless of which column is absent. Columns present in the new
record keep their value, and no column is discarded.

**Validates: Requirements 7.2**

The specific examples and edge cases (first-seen ordering, per-source isolation,
column rename) are covered by ``test_schema_manager``; this module asserts the
universal marker-insertion property across many generated column universes and
arbitrary present/absent subsets.

A fresh ``SchemaManager`` is constructed inside the test body for every
generated example so each example is fully isolated and Hypothesis never shares
registry state between examples.
"""

from __future__ import annotations

from collections import OrderedDict

from hypothesis import given, settings
from hypothesis import strategies as st

from tracker.models import RawRecord, SourceType
from tracker.schema import SchemaManager

# A schema-manager column is matched by its canonical key (lowercase,
# alphanumerics only). To make "previously seen" sets unambiguous we generate
# column names whose canonical keys are distinct, so each name refers to a
# distinct logical column with no accidental aliasing.
_NAME_CHARS = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    min_size=1,
    max_size=8,
)


def _canonical(name: str) -> str:
    return name.lower()


@st.composite
def column_universe(draw):
    """Generate an ordered list of column names with distinct canonical keys."""
    names = draw(
        st.lists(_NAME_CHARS, min_size=1, max_size=8, unique_by=_canonical)
    )
    return names


SOURCES = st.sampled_from(list(SourceType))
VALUES = st.text(min_size=0, max_size=6)


@settings(max_examples=100)
@given(
    source=SOURCES,
    names=column_universe(),
    data=st.data(),
)
def test_absent_previously_seen_columns_get_missing_marker(source, names, data):
    manager = SchemaManager()

    # Register the "previously-seen" set of columns for this source. Use a
    # first RawRecord normalize so registration goes through the same path the
    # production code uses.
    first_columns = OrderedDict(
        (name, data.draw(VALUES, label=f"seen-{name}")) for name in names
    )
    manager.normalize(
        RawRecord(source=source, entity="seed", columns=first_columns)
    )
    assert set(manager.seen_columns(source)) == set(names)

    # Choose an arbitrary subset of the previously-seen columns to keep present
    # in the next record (this exercises "all present", "some absent", and
    # "all absent" cases).
    present_flags = data.draw(
        st.lists(st.booleans(), min_size=len(names), max_size=len(names)),
        label="present-flags",
    )
    present_names = [n for n, keep in zip(names, present_flags) if keep]
    absent_names = [n for n, keep in zip(names, present_flags) if not keep]

    present_values = {
        name: data.draw(VALUES, label=f"present-{name}") for name in present_names
    }
    second_columns = OrderedDict((name, present_values[name]) for name in present_names)

    rec = manager.normalize(
        RawRecord(source=source, entity="next", columns=second_columns)
    )
    stored = rec.extra_columns

    # Every previously-seen column is present in the stored record.
    for name in names:
        assert name in stored, f"previously-seen column {name!r} missing from record"

    # Columns present in the new record keep their value.
    for name in present_names:
        assert stored[name] == present_values[name]

    # Previously-seen columns absent from the new record carry an explicit
    # None missing-value marker.
    for name in absent_names:
        assert stored[name] is None, (
            f"absent previously-seen column {name!r} should have a None marker"
        )

    # No column is discarded: the stored map covers exactly the previously-seen
    # universe (no new columns were introduced in the second record).
    assert set(stored) == set(names)


@settings(max_examples=100)
@given(
    source=SOURCES,
    seen=column_universe(),
    data=st.data(),
)
def test_apply_missing_markers_directly_over_arbitrary_present_subset(source, seen, data):
    """apply_missing_markers alone (without normalize) satisfies Property 3.

    Registers an arbitrary previously-seen set, then applies markers to an
    arbitrary subset of present columns and asserts the same invariants.
    """
    manager = SchemaManager()
    manager.register_columns(source, seen)

    present_flags = data.draw(
        st.lists(st.booleans(), min_size=len(seen), max_size=len(seen)),
        label="present-flags",
    )
    present = {
        name: data.draw(VALUES, label=f"v-{name}")
        for name, keep in zip(seen, present_flags)
        if keep
    }

    result = manager.apply_missing_markers(source, dict(present))

    # every previously-seen column present
    for name in seen:
        assert name in result
    # present values preserved
    for name, value in present.items():
        assert result[name] == value
    # absent previously-seen columns get None markers
    for name in seen:
        if name not in present:
            assert result[name] is None
    # nothing discarded, no extraneous keys
    assert set(result) == set(seen)
