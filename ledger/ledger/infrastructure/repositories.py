"""SQLite adapters for the application-layer ports."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Iterator, Optional, Sequence

from ledger.application.ports import (
    AccountRepository,
    AuditRepository,
    IdempotencyRecord,
    IdempotencyRepository,
    TransactionRepository,
)
from ledger.domain import Account, AccountType, Entry, EntryDirection, Transaction

_GENESIS_HASH = "0" * 64


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SqliteAccountRepository(AccountRepository):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add(self, account: Account) -> None:
        self._conn.execute(
            "INSERT INTO accounts (id, name, type, currency, balance, allow_negative, version, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account.id,
                account.name,
                account.type.value,
                account.currency,
                account.balance,
                int(account.allow_negative),
                account.version,
                account.created_at.isoformat(),
            ),
        )

    def get(self, account_id: str) -> Optional[Account]:
        row = self._conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        return self._row_to_account(row) if row else None

    def get_many_for_update(self, account_ids: Sequence[str]) -> dict[str, Account]:
        # Deterministic (sorted) order: with row-locking databases this is the
        # classic deadlock-avoidance discipline. SQLite serializes writers, but
        # we keep the discipline so the code ports to Postgres unchanged.
        result: dict[str, Account] = {}
        for account_id in sorted(set(account_ids)):
            account = self.get(account_id)
            if account is not None:
                result[account_id] = account
        return result

    def update_balance(self, account_id: str, new_balance: int, new_version: int) -> None:
        cur = self._conn.execute(
            "UPDATE accounts SET balance = ?, version = ? WHERE id = ? AND version = ?",
            (new_balance, new_version, account_id, new_version - 1),
        )
        if cur.rowcount != 1:
            # Optimistic concurrency check: another writer moved the account
            # under us. Cannot happen under SQLite's single-writer model, but
            # is load-bearing on MVCC databases - fail loudly, never silently.
            raise sqlite3.IntegrityError(
                f"optimistic lock failure on account {account_id} (version {new_version - 1})"
            )

    def list_all(self) -> list[Account]:
        rows = self._conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        return [self._row_to_account(r) for r in rows]

    @staticmethod
    def _row_to_account(row: sqlite3.Row) -> Account:
        return Account(
            id=row["id"],
            name=row["name"],
            type=AccountType(row["type"]),
            currency=row["currency"],
            balance=row["balance"],
            allow_negative=bool(row["allow_negative"]),
            version=row["version"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )


class SqliteTransactionRepository(TransactionRepository):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add(self, transaction: Transaction) -> None:
        next_seq = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM transactions"
        ).fetchone()[0]
        self._conn.execute(
            "INSERT INTO transactions (id, seq, description, currency, metadata, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                transaction.id,
                next_seq,
                transaction.description,
                transaction.currency,
                json.dumps(dict(transaction.metadata), sort_keys=True),
                transaction.created_at.isoformat(),
            ),
        )
        self._conn.executemany(
            "INSERT INTO entries (transaction_id, account_id, direction, amount, currency)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (transaction.id, e.account_id, e.direction.value, e.amount, e.currency)
                for e in transaction.entries
            ],
        )

    def get(self, transaction_id: str) -> Optional[Transaction]:
        row = self._conn.execute(
            "SELECT * FROM transactions WHERE id = ?", (transaction_id,)
        ).fetchone()
        if row is None:
            return None
        return self._hydrate(row)

    def list_entries_for_account(self, account_id: str) -> list[Entry]:
        rows = self._conn.execute(
            "SELECT * FROM entries WHERE account_id = ? ORDER BY id", (account_id,)
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def iter_all_entries(self) -> Iterator[Entry]:
        for row in self._conn.execute("SELECT * FROM entries ORDER BY id"):
            yield self._row_to_entry(row)

    def list_transactions(self, limit: int, offset: int) -> list[Transaction]:
        rows = self._conn.execute(
            "SELECT * FROM transactions ORDER BY seq DESC LIMIT ? OFFSET ?", (limit, offset)
        ).fetchall()
        return [self._hydrate(r) for r in rows]

    def _hydrate(self, row: sqlite3.Row) -> Transaction:
        entry_rows = self._conn.execute(
            "SELECT * FROM entries WHERE transaction_id = ? ORDER BY id", (row["id"],)
        ).fetchall()
        return Transaction(
            entries=tuple(self._row_to_entry(r) for r in entry_rows),
            description=row["description"],
            id=row["id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            metadata=tuple(sorted(json.loads(row["metadata"]).items())),
        )

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> Entry:
        return Entry(
            account_id=row["account_id"],
            direction=EntryDirection(row["direction"]),
            amount=row["amount"],
            currency=row["currency"],
        )


class SqliteIdempotencyRepository(IdempotencyRepository):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def get(self, key: str) -> Optional[IdempotencyRecord]:
        row = self._conn.execute(
            "SELECT * FROM idempotency_keys WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return IdempotencyRecord(
            key=row["key"],
            request_hash=row["request_hash"],
            response_json=row["response_json"],
            created_at=row["created_at"],
        )

    def put(self, record: IdempotencyRecord) -> None:
        self._conn.execute(
            "INSERT INTO idempotency_keys (key, request_hash, response_json, created_at)"
            " VALUES (?, ?, ?, ?)",
            (record.key, record.request_hash, record.response_json, record.created_at),
        )


class SqliteAuditRepository(AuditRepository):
    """Hash-chained audit log: each event's hash covers the previous hash,
    so any insertion, deletion, or edit anywhere in history breaks the chain
    and is detected by verification."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def append(self, event_type: str, payload_json: str) -> None:
        prev = self.last_hash()
        created_at = _now()
        digest = self.compute_hash(prev, event_type, payload_json, created_at)
        self._conn.execute(
            "INSERT INTO audit_log (event_type, payload, created_at, prev_hash, hash)"
            " VALUES (?, ?, ?, ?, ?)",
            (event_type, payload_json, created_at, prev, digest),
        )

    def iter_events(self) -> Iterator[dict]:
        for row in self._conn.execute("SELECT * FROM audit_log ORDER BY seq"):
            yield {
                "seq": row["seq"],
                "event_type": row["event_type"],
                "payload": json.loads(row["payload"]),
                "created_at": row["created_at"],
                "prev_hash": row["prev_hash"],
                "hash": row["hash"],
            }

    def last_hash(self) -> str:
        row = self._conn.execute(
            "SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        return row["hash"] if row else _GENESIS_HASH

    @staticmethod
    def compute_hash(prev_hash: str, event_type: str, payload_json: str, created_at: str) -> str:
        material = f"{prev_hash}|{event_type}|{payload_json}|{created_at}".encode()
        return hashlib.sha256(material).hexdigest()
