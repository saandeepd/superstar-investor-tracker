"""Data_Store - local SQLite persistence via SQLAlchemy with dedup and retention.

Exposes the SQLAlchemy ORM table models, the database initialization helpers,
and the :class:`DataStore` high-level persistence operations (upsert/dedup,
completion tracking, queries, and enrichment).
"""

from __future__ import annotations

from .database import DEFAULT_DB_FILENAME, create_db_engine, init_db
from .datastore import (
    DataStore,
    DealFilters,
    EnrichmentData,
    FundFilters,
    HoldingFilters,
    RetentionError,
    RetentionFailure,
)
from .tables import (
    Base,
    BulkDeal,
    CollectionError,
    CollectionState,
    Holding,
    MutualFundHolding,
    PriceHistory,
    SourceColumn,
    Stock,
)

__all__ = [
    # engine / init
    "DEFAULT_DB_FILENAME",
    "create_db_engine",
    "init_db",
    # high-level operations
    "DataStore",
    "RetentionError",
    "RetentionFailure",
    "HoldingFilters",
    "DealFilters",
    "FundFilters",
    "EnrichmentData",
    # ORM models
    "Base",
    "Holding",
    "BulkDeal",
    "MutualFundHolding",
    "Stock",
    "PriceHistory",
    "SourceColumn",
    "CollectionState",
    "CollectionError",
]
