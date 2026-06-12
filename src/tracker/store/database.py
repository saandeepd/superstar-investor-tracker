"""Database engine creation and initialization for the Data_Store.

Creates a SQLite engine bound to a local file, enables WAL journal mode on
every connection via a ``connect`` event listener (so concurrent reads do not
block the single writer), and creates the schema. ``init_db`` is the entry
point used at startup: it ensures the parent directory and DB file exist and
that every table from :mod:`tracker.store.tables` is created.
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, event

from .tables import Base

# Default on-disk location for the local-first database file.
DEFAULT_DB_FILENAME = "tracker.db"


def _enable_sqlite_wal(dbapi_connection, _connection_record) -> None:
    """Enable WAL journal mode and sane defaults on each SQLite connection.

    WAL lets readers proceed while a single writer is active, which suits the
    single-writer/many-reader access pattern of this local app. Foreign-key
    enforcement is also turned on (SQLite leaves it off by default).
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def create_db_engine(db_path: str | os.PathLike[str], *, echo: bool = False) -> Engine:
    """Create a SQLite :class:`~sqlalchemy.Engine` for ``db_path`` with WAL enabled.

    The parent directory is created if needed. A ``connect`` event listener
    applies WAL mode to every new DBAPI connection. This only constructs the
    engine; call :func:`init_db` (or ``Base.metadata.create_all``) to create
    the schema.
    """
    path = Path(db_path)
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(f"sqlite:///{path}", echo=echo, future=True)
    event.listen(engine, "connect", _enable_sqlite_wal)
    return engine


def init_db(db_path: str | os.PathLike[str], *, echo: bool = False) -> Engine:
    """Initialize the local database file and create all tables.

    Creates the engine (enabling WAL), creates the local DB file and the full
    schema if they do not yet exist, and returns the ready-to-use engine.
    """
    engine = create_db_engine(db_path, echo=echo)
    Base.metadata.create_all(engine)
    return engine


__all__ = [
    "DEFAULT_DB_FILENAME",
    "create_db_engine",
    "init_db",
]
