"""Property test for Schema_Manager flexible column storage (task 5.4).

**Property 2: Flexible column storage preserves every source column and its name**

*For any* raw record with an arbitrary set of source columns, the stored
record's flexible column map contains an entry for every source column, keyed
by the original source column name, with no column discarded.

**Validates: Requirements 7.1, 7.3**

Strategy
--------
We generate an ``OrderedDict`` of arbitrary source columns: distinct exact
column names drawn from varied text (letters, digits, spaces, punctuation)
mapped to raw values that are either a string or ``None`` (an empty cell).
A :class:`RawRecord` is built for an arbitrary source type and normalized with
a **fresh** :class:`SchemaManager` per example, so the per-source seen-columns
registry (task 5.2) never injects missing-value markers carried over from a
prior example — this isolates the pure passthrough behaviour under test.

We assert that every original column name appears in ``extra_columns`` keyed by
its exact original spelling with its exact original value, that no column is
discarded, and that no spurious columns are introduced. Column names are
generated distinct on their exact spelling so the assertion stays clean even
though differently-spelled names may canonicalize identically for core-field
resolution (``extra_columns`` keys are unique by exact string regardless).
"""

from __future__ import annotations

from collections import OrderedDict

from hypothesis import given
from hypothesis import strategies as st

from tracker.models import RawRecord, SourceType
from tracker.schema import SchemaManager

# Column names: varied text including spaces and punctuation, non-empty.
_COLUMN_NAMES = st.text(
    alphabet=st.characters(
        whitelist_categories=("Lu", "Ll", "Nd", "Pc", "Pd", "Po", "Zs"),
        min_codepoint=32,
        max_codepoint=0x7E,
    ),
    min_size=1,
    max_size=24,
).map(lambda s: s.strip()).filter(lambda s: len(s) > 0)

# Cell values: either a raw string or None (an empty / missing cell).
_CELL_VALUES = st.one_of(st.none(), st.text(max_size=32))


@st.composite
def raw_records(draw) -> RawRecord:
    """A RawRecord with an arbitrary set of distinct-named source columns."""
    names = draw(
        st.lists(_COLUMN_NAMES, min_size=0, max_size=12, unique=True)
    )
    columns: "OrderedDict[str, str | None]" = OrderedDict()
    for name in names:
        columns[name] = draw(_CELL_VALUES)
    source = draw(st.sampled_from(list(SourceType)))
    entity = draw(st.text(max_size=20))
    return RawRecord(source=source, entity=entity, columns=columns)


@given(raw=raw_records())
def test_flexible_storage_preserves_every_source_column(raw: RawRecord) -> None:
    # A fresh manager per example: no prior registry => no injected markers.
    manager = SchemaManager()
    rec = manager.normalize(raw)

    # Every source column is present, keyed by its exact original name,
    # with its exact original value — nothing discarded (Req 7.1, 7.3).
    for name, value in raw.columns.items():
        assert name in rec.extra_columns, f"column {name!r} was discarded"
        assert rec.extra_columns[name] == value

    # No spurious columns introduced: with a fresh manager the flexible map is
    # exactly the source columns (markers are only added for previously-seen
    # columns, of which there are none here).
    assert rec.extra_columns == dict(raw.columns)
    # Original names preserved exactly (same key set, same spelling).
    assert set(rec.extra_columns.keys()) == set(raw.columns.keys())
