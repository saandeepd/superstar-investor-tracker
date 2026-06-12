"""Unit tests for the Data_Store SQLAlchemy models and database initialization.

Covers: every table is created, the local DB file is created on init, WAL mode
is enabled on connect, and the natural-key unique constraints reject duplicate
rows for HOLDINGS, MUTUAL_FUND_HOLDINGS, and BULK_DEALS.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tracker.store import (
    BulkDeal,
    Holding,
    MutualFundHolding,
    Stock,
    create_db_engine,
    init_db,
)

EXPECTED_TABLES = {
    "HOLDINGS",
    "BULK_DEALS",
    "MUTUAL_FUND_HOLDINGS",
    "STOCKS",
    "PRICE_HISTORY",
    "SOURCE_COLUMNS",
    "COLLECTION_STATE",
    "COLLECTION_ERRORS",
}


def test_init_db_creates_file(tmp_path):
    db_file = tmp_path / "tracker.db"
    assert not db_file.exists()
    init_db(db_file)
    assert db_file.exists()


def test_init_db_creates_nested_directory(tmp_path):
    db_file = tmp_path / "nested" / "dir" / "tracker.db"
    init_db(db_file)
    assert db_file.exists()


def test_all_tables_created(tmp_path):
    engine = init_db(tmp_path / "tracker.db")
    table_names = set(inspect(engine).get_table_names())
    assert EXPECTED_TABLES.issubset(table_names)


def test_wal_mode_enabled(tmp_path):
    engine = init_db(tmp_path / "tracker.db")
    with engine.connect() as conn:
        mode = conn.execute(text("PRAGMA journal_mode")).scalar()
    assert str(mode).lower() == "wal"


def test_foreign_keys_enabled(tmp_path):
    engine = create_db_engine(tmp_path / "tracker.db")
    with engine.connect() as conn:
        fk = conn.execute(text("PRAGMA foreign_keys")).scalar()
    assert int(fk) == 1


def _add_stock(session: Session, stock_id: str = "INFY") -> None:
    session.add(Stock(stock_id=stock_id))
    session.commit()


def test_holdings_unique_constraint(tmp_path):
    engine = init_db(tmp_path / "tracker.db")
    with Session(engine) as session:
        _add_stock(session)
        session.add(
            Holding(
                source="INDIVIDUAL",
                entity="Investor A",
                stock_id="INFY",
                reporting_period="2024-Q1",
            )
        )
        session.commit()
        session.add(
            Holding(
                source="INDIVIDUAL",
                entity="Investor A",
                stock_id="INFY",
                reporting_period="2024-Q1",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_mutual_fund_unique_constraint(tmp_path):
    engine = init_db(tmp_path / "tracker.db")
    with Session(engine) as session:
        _add_stock(session, "TCS")
        session.add(
            MutualFundHolding(
                fund_name="Fund X", stock_id="TCS", reporting_period="2024-03"
            )
        )
        session.commit()
        session.add(
            MutualFundHolding(
                fund_name="Fund X", stock_id="TCS", reporting_period="2024-03"
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_bulk_deal_unique_constraint(tmp_path):
    engine = init_db(tmp_path / "tracker.db")
    with Session(engine) as session:
        _add_stock(session, "TCS")
        kwargs = dict(
            source="BULK_BLOCK",
            entity="Trader X",
            stock_id="TCS",
            deal_date=date(2024, 5, 1),
            deal_type="BUY",
            quantity=1000.0,
            price=3500.5,
        )
        session.add(BulkDeal(**kwargs))
        session.commit()
        session.add(BulkDeal(**kwargs))
        with pytest.raises(IntegrityError):
            session.commit()


def test_bulk_deal_distinct_quantity_allowed(tmp_path):
    engine = init_db(tmp_path / "tracker.db")
    with Session(engine) as session:
        _add_stock(session, "TCS")
        base = dict(
            source="BULK_BLOCK",
            entity="Trader X",
            stock_id="TCS",
            deal_date=date(2024, 5, 1),
            deal_type="BUY",
            price=3500.5,
        )
        session.add(BulkDeal(quantity=1000.0, **base))
        session.add(BulkDeal(quantity=2000.0, **base))
        session.commit()  # different quantity => distinct natural key, no error
        assert session.query(BulkDeal).count() == 2


def test_json_columns_round_trip(tmp_path):
    engine = init_db(tmp_path / "tracker.db")
    with Session(engine) as session:
        session.add(
            Stock(
                stock_id="INFY",
                enrichment_data={"sector": "IT", "marketCap": 12345},
            )
        )
        session.flush()
        session.add(
            Holding(
                source="INDIVIDUAL",
                entity="Investor A",
                stock_id="INFY",
                reporting_period="2024-Q1",
                extra_columns={"Qty": "100", "New Col": None},
                scraped_at=datetime(2024, 1, 1, 12, 0, 0),
            )
        )
        session.commit()
    with Session(engine) as session:
        stock = session.get(Stock, "INFY")
        assert stock.enrichment_data == {"sector": "IT", "marketCap": 12345}
        holding = session.query(Holding).one()
        assert holding.extra_columns == {"Qty": "100", "New Col": None}
