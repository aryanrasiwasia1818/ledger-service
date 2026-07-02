"""SQLite Unit of Work.

One `with` block == one atomic database transaction. `BEGIN IMMEDIATE`
acquires the write lock up front, giving serializable writer isolation.
Any exception (including SimulatedCrash) rolls everything back - the
database can never be observed in a half-written state.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ledger.application.ports import UnitOfWork
from ledger.infrastructure.database import connect
from ledger.infrastructure.repositories import (
    SqliteAccountRepository,
    SqliteAuditRepository,
    SqliteIdempotencyRepository,
    SqliteTransactionRepository,
)


class SqliteUnitOfWork(UnitOfWork):
    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._conn: sqlite3.Connection | None = None
        self._committed = False

    def __enter__(self) -> "SqliteUnitOfWork":
        self._conn = connect(self._db_path)
        self._committed = False
        self._conn.execute("BEGIN IMMEDIATE")
        self.accounts = SqliteAccountRepository(self._conn)
        self.transactions = SqliteTransactionRepository(self._conn)
        self.idempotency = SqliteIdempotencyRepository(self._conn)
        self.audit = SqliteAuditRepository(self._conn)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        assert self._conn is not None
        try:
            if not self._committed:
                self._conn.rollback()
        finally:
            self._conn.close()
            self._conn = None

    def commit(self) -> None:
        assert self._conn is not None, "commit() outside of `with` block"
        self._conn.commit()
        self._committed = True

    def rollback(self) -> None:
        assert self._conn is not None
        self._conn.rollback()


class SqliteUnitOfWorkFactory:
    """Callable factory injected into services: each call yields a fresh,
    independent unit of work (and its own connection - safe across threads)."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)

    def __call__(self) -> SqliteUnitOfWork:
        return SqliteUnitOfWork(self._db_path)
