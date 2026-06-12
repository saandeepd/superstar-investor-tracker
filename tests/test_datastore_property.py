"""Property test for Data_Store deduplication and retention (task 4.3).

**Property 9: Persistence deduplicates by natural key and retains data**

*For any* sequence of records persisted across one or more runs, the Data_Store
contains exactly one row per distinct natural key, a re-persisted key updates the
existing row to the latest values rather than creating a duplicate, every
persisted key remains queryable afterward, and querying a persisted record
returns the stored values.

**Validates: Requirements 6.1, 6.2, 6.3**

Strategy
--------
We generate a sequence of :class:`~tracker.models.NormalizedRecord` objects
drawn from a deliberately *small* key space (a handful of entities, stock ids,
reporting periods, deal attributes) so natural-key collisions occur frequently
and the update-to-latest path is exercised. Each record carries an
``extra_columns`` payload that varies independently of its key, so re-persisting
a key with a different payload lets us assert that the stored row reflects the
*last* write.

The natural keys mirror the design's Data_Store notes:

- HOLDINGS:               ``(source, entity, stock_id, reporting_period)``
- MUTUAL_FUND_HOLDINGS:   ``(fund_name, stock_id, reporting_period)``
- BULK_DEALS:             ``(source, entity, stock_id, deal_date, deal_type, quantity, price)``

A fresh on-disk SQLite database is created *inside the test body* per example
(via :class:`tempfile.TemporaryDirectory`, not a function-scoped fixture) so
Hypothesis does not trip the function-scoped-fixture health check.
"""

from __future__ import annotations

import string
import tempfile
from datetime import date
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from tracker.models import NormalizedRecord, SourceType, UpsertOutcome
from tracker.store import DataStore, FundFilters, HoldingFilters

# --- Constrained key-space domains (force frequent natural-key collisions) ---

_HOLDING_SOURCES = [SourceType.INDIVIDUAL, SourceType.INSTITUTIONAL, SourceType.FII]
_ENTITIES = ["Investor A", "Investor B", "Investor C"]
_FUND_NAMES = ["Fund X", "Fund Y", "Fund Z"]
_STOCK_IDS = ["S1", "S2", "S3", "S4"]
_PERIODS = ["2024-Q1", "2024-Q2", "2024-03", "2024-04"]
_DEAL_TYPES = ["BUY", "SELL"]
_QUANTITIES = [100.0, 200.0, 500.0]
_PRICES = [10.0, 25.5, 99.9]
_DEAL_DATES = [date(2024, 5, 1), date(2024, 5, 2)]

# extra_columns payloads vary independently of the natural key so the
# "update to the latest values" behaviour is observable.
_COL_KEYS = st.sampled_from(["Qty", "Pct", "Value", "Note"])
_COL_VALS = st.one_of(
    st.none(),
    st.text(alphabet=string.ascii_letters + string.digits, max_size=6),
)
_EXTRA_COLUMNS = st.dictionaries(_COL_KEYS, _COL_VALS, max_size=4)


@st.composite
def _holding_record(draw):
    source = draw(st.sampled_from(_HOLDING_SOURCES))
    entity = draw(st.sampled_from(_ENTITIES))
    stock_id = draw(st.sampled_from(_STOCK_IDS))
    reporting_period = draw(st.sampled_from(_PERIODS))
    extra = draw(_EXTRA_COLUMNS)
    rec = NormalizedRecord(
        source=source,
        entity=entity,
        stock_id=stock_id,
        reporting_period=reporting_period,
        extra_columns=extra,
    )
    key = ("HOLDING", source.value, entity, stock_id, reporting_period)
    return rec, key, "holding"


@st.composite
def _fund_record(draw):
    fund_name = draw(st.sampled_from(_FUND_NAMES))
    stock_id = draw(st.sampled_from(_STOCK_IDS))
    reporting_period = draw(st.sampled_from(_PERIODS))
    extra = draw(_EXTRA_COLUMNS)
    rec = NormalizedRecord(
        source=SourceType.MUTUAL_FUND,
        entity=fund_name,
        stock_id=stock_id,
        reporting_period=reporting_period,
        extra_columns=extra,
    )
    key = ("FUND", fund_name, stock_id, reporting_period)
    return rec, key, "fund"


@st.composite
def _deal_record(draw):
    entity = draw(st.sampled_from(_ENTITIES))
    stock_id = draw(st.sampled_from(_STOCK_IDS))
    deal_type = draw(st.sampled_from(_DEAL_TYPES))
    quantity = draw(st.sampled_from(_QUANTITIES))
    price = draw(st.sampled_from(_PRICES))
    deal_date = draw(st.sampled_from(_DEAL_DATES))
    extra = draw(_EXTRA_COLUMNS)
    rec = NormalizedRecord(
        source=SourceType.BULK_BLOCK,
        entity=entity,
        stock_id=stock_id,
        deal_type=deal_type,
        quantity=quantity,
        price=price,
        deal_date=deal_date,
        extra_columns=extra,
    )
    key = ("DEAL", entity, stock_id, deal_date, deal_type, quantity, price)
    return rec, key, "deal"


_RECORD = st.one_of(_holding_record(), _fund_record(), _deal_record())
_RECORD_SEQUENCE = st.lists(_RECORD, min_size=1, max_size=25)


@settings(deadline=None)
@given(records=_RECORD_SEQUENCE)
def test_persistence_deduplicates_by_natural_key_and_retains(records):
    """Property 9: dedup by natural key, update-to-latest, and retention."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))

        seen_keys: set[tuple] = set()
        expected_extra: dict[tuple, dict] = {}
        table_keys: dict[str, set[tuple]] = {"holding": set(), "fund": set(), "deal": set()}

        # Persist the whole sequence, asserting INSERTED on first sight of a key
        # and UPDATED on every subsequent re-persist of the same key (6.2).
        for rec, key, kind in records:
            outcome = store.upsert_record(rec)
            if key in seen_keys:
                assert outcome is UpsertOutcome.UPDATED, (
                    f"re-persisting key {key} should UPDATE, got {outcome}"
                )
            else:
                assert outcome is UpsertOutcome.INSERTED, (
                    f"first persist of key {key} should INSERT, got {outcome}"
                )
                seen_keys.add(key)
            # The latest write for this key wins.
            expected_extra[key] = dict(rec.extra_columns)
            table_keys[kind].add(key)

        holdings = store.query_holdings()
        funds = store.query_funds()
        deals = store.query_deals()

        # Exactly one row per distinct natural key, no duplicates (6.1, 6.2).
        assert len(holdings) == len(table_keys["holding"])
        assert len(funds) == len(table_keys["fund"])
        assert len(deals) == len(table_keys["deal"])

        # Every persisted holding key remains queryable and returns the stored
        # (latest) values (6.3).
        for key in table_keys["holding"]:
            _, source_value, entity, stock_id, reporting_period = key
            rows = store.query_holdings(
                HoldingFilters(
                    source=source_value,
                    entity=entity,
                    stock_id=stock_id,
                    reporting_period=reporting_period,
                )
            )
            assert len(rows) == 1, f"holding key {key} not uniquely queryable"
            assert rows[0].extra_columns == expected_extra[key]

        # Every persisted fund key remains queryable and returns latest values.
        for key in table_keys["fund"]:
            _, fund_name, stock_id, reporting_period = key
            rows = store.query_funds(
                FundFilters(
                    fund_name=fund_name,
                    stock_id=stock_id,
                    reporting_period=reporting_period,
                )
            )
            assert len(rows) == 1, f"fund key {key} not uniquely queryable"
            assert rows[0].extra_columns == expected_extra[key]

        # Deal filters cannot isolate on quantity/price, so reconstruct the full
        # natural key from each stored row and check the set matches and that
        # every row reflects the latest write.
        deals_by_key = {
            (
                "DEAL",
                row.entity,
                row.stock_id,
                row.deal_date,
                row.deal_type,
                row.quantity,
                row.price,
            ): row
            for row in deals
        }
        assert set(deals_by_key) == table_keys["deal"]
        for key, row in deals_by_key.items():
            assert row.extra_columns == expected_extra[key]


def test_repersist_same_key_updates_not_duplicates():
    """Example: re-persisting a holding key updates in place, no duplicate row."""
    with tempfile.TemporaryDirectory() as tmpdir:
        store = DataStore(str(Path(tmpdir) / "tracker.db"))

        first = NormalizedRecord(
            source=SourceType.INDIVIDUAL,
            entity="Investor A",
            stock_id="INFY",
            reporting_period="2024-Q1",
            extra_columns={"Qty": "100"},
        )
        second = NormalizedRecord(
            source=SourceType.INDIVIDUAL,
            entity="Investor A",
            stock_id="INFY",
            reporting_period="2024-Q1",
            extra_columns={"Qty": "250", "New Col": None},
        )

        assert store.upsert_record(first) is UpsertOutcome.INSERTED
        assert store.upsert_record(second) is UpsertOutcome.UPDATED

        rows = store.query_holdings(
            HoldingFilters(entity="Investor A", stock_id="INFY")
        )
        assert len(rows) == 1
        assert rows[0].extra_columns == {"Qty": "250", "New Col": None}


def test_records_retained_across_separate_runs():
    """Example: records persisted in an earlier run remain queryable later (6.3)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "tracker.db")

        run_one = DataStore(db_path)
        run_one.upsert_record(
            NormalizedRecord(
                source=SourceType.INDIVIDUAL,
                entity="Investor A",
                stock_id="TCS",
                reporting_period="2024-Q1",
                extra_columns={"Qty": "10"},
            )
        )

        # A fresh DataStore over the same file simulates a later Collection_Run.
        run_two = DataStore(db_path)
        rows = run_two.query_holdings(HoldingFilters(entity="Investor A"))
        assert len(rows) == 1
        assert rows[0].stock_id == "TCS"
        assert rows[0].extra_columns == {"Qty": "10"}
