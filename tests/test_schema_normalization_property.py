"""Property test for Schema_Manager core-field normalization (task 5.3).

**Property 1: Normalization preserves required core fields**

*For any* raw record of a given source type whose source columns include the
fields required for that type, the normalized record preserves those core
fields:

* holdings (INDIVIDUAL / INSTITUTIONAL / FII) carry entity, stock_id, and
  reporting_period;
* bulk/block deals carry stock_id, entity, deal_type, quantity, price, and
  deal_date;
* mutual fund records carry fund name (entity), stock_id, holding-change, and
  reporting_period (holding-change is preserved by name in ``extra_columns``,
  which has no dedicated core field).

**Validates: Requirements 1.4, 2.2, 2.3, 3.2**

Strategy
--------
Per source type we build a :class:`~tracker.models.RawRecord` whose ``columns``
include a *canonical alias* the :class:`~tracker.schema.SchemaManager`
recognizes for each required field (e.g. ``"Stock"`` for stock_id,
``"Quarter"``/``"Month"`` for the reporting period, ``"Client Name"`` for the
deal entity, ``"Deal Type"``/``"Quantity"``/``"Price"``/``"Deal Date"`` for
deals, and ``"Fund Name"`` + ``"Holding Change"`` for funds). All generated
values are kept *parseable* (clean stock/entity tokens, canonical period keys,
plain numeric strings, ISO dates) so the expected normalized value is known
exactly, and we assert ``normalize`` maps each required field correctly. The
entity is exercised on both paths: carried explicitly on ``RawRecord.entity``
and resolved from an alias column when the explicit entity is blank.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from tracker.models import RawRecord, SourceType
from tracker.schema import SchemaManager

_HOLDING_SOURCES = (SourceType.INDIVIDUAL, SourceType.INSTITUTIONAL, SourceType.FII)

# Cell values the Schema_Manager treats as "missing" (cleaned to ``None``).
_MISSING_MARKERS = {"", "-", "--", "\u2014", "N/A", "n/a", "NA"}


def _clean_token() -> st.SearchStrategy[str]:
    """Tokens that survive ``_clean`` unchanged (no surrounding whitespace, not
    a missing-value marker), so the normalized field equals the generated value.
    """
    return (
        st.text(
            alphabet=st.characters(min_codepoint=33, max_codepoint=126),
            min_size=1,
            max_size=24,
        )
        .map(str.strip)
        .filter(lambda s: s != "" and s not in _MISSING_MARKERS)
    )


@st.composite
def _numeric_str(draw: st.DrawFn) -> str:
    """A plain numeric string (no separators) that ``parse_number`` reads as
    exactly ``float(<the string>)``."""
    whole = draw(st.integers(min_value=0, max_value=10_000_000))
    places = draw(st.integers(min_value=0, max_value=4))
    if places == 0:
        return str(whole)
    frac = draw(st.integers(min_value=0, max_value=10**places - 1))
    return f"{whole}.{frac:0{places}d}"


@st.composite
def _period(draw: st.DrawFn) -> tuple[str, str]:
    """Return ``(column_value, expected_canonical_key)`` for a quarter or month."""
    year = draw(st.integers(min_value=2000, max_value=2035))
    if draw(st.booleans()):
        quarter = draw(st.integers(min_value=1, max_value=4))
        key = f"{year}-Q{quarter}"
    else:
        month = draw(st.integers(min_value=1, max_value=12))
        key = f"{year}-{month:02d}"
    return key, key


_DATES = st.dates(min_value=date(1990, 1, 1), max_value=date(2035, 12, 31))


# --- Holdings: entity, stock_id, reporting_period (Req 1.4) -----------------


@given(
    source=st.sampled_from(_HOLDING_SOURCES),
    entity=_clean_token(),
    stock_id=_clean_token(),
    period=_period(),
    entity_in_column=st.booleans(),
)
def test_holding_normalization_preserves_core_fields(
    source, entity, stock_id, period, entity_in_column
):
    period_value, expected_period = period
    period_col = "Quarter" if "-Q" in period_value else "Month"
    columns = OrderedDict(
        [("Investor", entity), ("Stock", stock_id), (period_col, period_value)]
    )
    raw = RawRecord(
        source=source,
        entity="" if entity_in_column else entity,
        columns=columns,
    )

    rec = SchemaManager().normalize(raw)

    assert rec.source is source
    assert rec.entity == entity
    assert rec.stock_id == stock_id
    assert rec.reporting_period == expected_period
    # holdings carry no deal fields
    assert rec.deal_type is None
    assert rec.quantity is None
    assert rec.price is None
    assert rec.deal_date is None


# --- Bulk/block deals: stock_id, entity, deal_type, qty, price, date --------
# (Req 2.2, 2.3)


@given(
    entity=_clean_token(),
    stock_id=_clean_token(),
    deal_type=_clean_token(),
    quantity=_numeric_str(),
    price=_numeric_str(),
    deal_date=_DATES,
    entity_in_column=st.booleans(),
)
def test_bulk_block_deal_normalization_preserves_core_fields(
    entity, stock_id, deal_type, quantity, price, deal_date, entity_in_column
):
    columns = OrderedDict(
        [
            ("Stock", stock_id),
            ("Client Name", entity),
            ("Deal Type", deal_type),
            ("Quantity", quantity),
            ("Price", price),
            ("Deal Date", deal_date.isoformat()),
        ]
    )
    raw = RawRecord(
        source=SourceType.BULK_BLOCK,
        entity="" if entity_in_column else entity,
        columns=columns,
    )

    rec = SchemaManager().normalize(raw)

    assert rec.source is SourceType.BULK_BLOCK
    assert rec.entity == entity
    assert rec.stock_id == stock_id
    assert rec.deal_type == deal_type
    assert rec.quantity == float(quantity)
    assert rec.price == float(price)
    assert rec.deal_date == deal_date
    # deals have no reporting period
    assert rec.reporting_period is None


# --- Mutual funds: fund name (entity), stock_id, holding-change, period -----
# (Req 3.2)


@given(
    fund=_clean_token(),
    stock_id=_clean_token(),
    holding_change=_numeric_str(),
    period=_period(),
    entity_in_column=st.booleans(),
)
def test_mutual_fund_normalization_preserves_core_fields(
    fund, stock_id, holding_change, period, entity_in_column
):
    period_value, expected_period = period
    period_col = "Quarter" if "-Q" in period_value else "Month"
    columns = OrderedDict(
        [
            ("Fund Name", fund),
            ("Stock", stock_id),
            ("Holding Change", holding_change),
            (period_col, period_value),
        ]
    )
    raw = RawRecord(
        source=SourceType.MUTUAL_FUND,
        entity="" if entity_in_column else fund,
        columns=columns,
    )

    rec = SchemaManager().normalize(raw)

    assert rec.source is SourceType.MUTUAL_FUND
    assert rec.entity == fund
    assert rec.stock_id == stock_id
    assert rec.reporting_period == expected_period
    # holding-change has no dedicated core field; preserved by name in extras
    assert rec.extra_columns["Holding Change"] == holding_change
