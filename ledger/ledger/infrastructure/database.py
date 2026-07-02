"""SQLite database setup.

Why SQLite for a correctness demo:
  * Real ACID transactions with a real write-ahead log.
  * A single writer at a time (BEGIN IMMEDIATE) gives serializable writes -
    the strongest isolation level - with zero configuration.
  * Zero external services: `./install.sh` and you're running.

The schema encodes defense-in-depth: the domain layer already refuses to
build invalid objects, and the schema *additionally* enforces positive
amounts, valid directions, and referential integrity, so even a bug that
bypassed the domain could not persist garbage.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    type           TEXT NOT NULL CHECK (type IN ('asset','liability','equity','revenue','expense')),
    currency       TEXT NOT NULL CHECK (length(currency) = 3),
    balance        INTEGER NOT NULL DEFAULT 0,
    allow_negative INTEGER NOT NULL DEFAULT 0,
    version        INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id          TEXT PRIMARY KEY,
    seq         INTEGER UNIQUE,          -- global posting order
    description TEXT NOT NULL,
    currency    TEXT NOT NULL,
    metadata    TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entries (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id TEXT NOT NULL REFERENCES transactions(id),
    account_id     TEXT NOT NULL REFERENCES accounts(id),
    direction      TEXT NOT NULL CHECK (direction IN ('debit','credit')),
    amount         INTEGER NOT NULL CHECK (amount > 0),
    currency       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entries_account ON entries(account_id);
CREATE INDEX IF NOT EXISTS idx_entries_txn     ON entries(transaction_id);

-- The idempotency record commits in the SAME transaction as the ledger
-- writes. That single fact is the exactly-once guarantee.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key           TEXT PRIMARY KEY,
    request_hash  TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

-- Append-only, hash-chained audit log. No UPDATE/DELETE is ever issued;
-- triggers below make mutation impossible even by accident.
CREATE TABLE IF NOT EXISTS audit_log (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    prev_hash  TEXT NOT NULL,
    hash       TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is immutable'); END;

CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is immutable'); END;
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a connection tuned for correctness under concurrency."""
    conn = sqlite3.connect(
        str(db_path),
        timeout=30.0,            # wait for the write lock instead of failing
        isolation_level=None,    # we manage BEGIN/COMMIT explicitly
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_schema(db_path: str | Path) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()
