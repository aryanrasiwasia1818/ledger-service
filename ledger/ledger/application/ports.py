"""Ports (interfaces) the application layer depends on.

Hexagonal architecture: services depend on these abstractions; the
infrastructure layer provides concrete adapters (SQLite today, Postgres
tomorrow) without a single service line changing. This is Dependency
Inversion in practice.
"""

from __future__ import annotations

import abc
from typing import Iterator, Optional, Sequence

from ledger.domain import Account, Entry, Transaction


class AccountRepository(abc.ABC):
    @abc.abstractmethod
    def add(self, account: Account) -> None: ...

    @abc.abstractmethod
    def get(self, account_id: str) -> Optional[Account]: ...

    @abc.abstractmethod
    def get_many_for_update(self, account_ids: Sequence[str]) -> dict[str, Account]:
        """Fetch accounts in a stable, deterministic order for locking."""

    @abc.abstractmethod
    def update_balance(self, account_id: str, new_balance: int, new_version: int) -> None: ...

    @abc.abstractmethod
    def list_all(self) -> list[Account]: ...


class TransactionRepository(abc.ABC):
    @abc.abstractmethod
    def add(self, transaction: Transaction) -> None: ...

    @abc.abstractmethod
    def get(self, transaction_id: str) -> Optional[Transaction]: ...

    @abc.abstractmethod
    def list_entries_for_account(self, account_id: str) -> list[Entry]: ...

    @abc.abstractmethod
    def iter_all_entries(self) -> Iterator[Entry]: ...

    @abc.abstractmethod
    def list_transactions(self, limit: int, offset: int) -> list[Transaction]: ...


class IdempotencyRecord:
    """Plain record of a completed idempotent operation."""

    __slots__ = ("key", "request_hash", "response_json", "created_at")

    def __init__(self, key: str, request_hash: str, response_json: str, created_at: str) -> None:
        self.key = key
        self.request_hash = request_hash
        self.response_json = response_json
        self.created_at = created_at


class IdempotencyRepository(abc.ABC):
    @abc.abstractmethod
    def get(self, key: str) -> Optional[IdempotencyRecord]: ...

    @abc.abstractmethod
    def put(self, record: IdempotencyRecord) -> None:
        """Insert the record. MUST participate in the surrounding unit of work
        so that the idempotency record and the ledger writes commit atomically -
        this atomicity is what makes exactly-once possible."""


class AuditRepository(abc.ABC):
    @abc.abstractmethod
    def append(self, event_type: str, payload_json: str) -> None:
        """Append a hash-chained, immutable audit event."""

    @abc.abstractmethod
    def iter_events(self) -> Iterator[dict]: ...

    @abc.abstractmethod
    def last_hash(self) -> str: ...


class UnitOfWork(abc.ABC):
    """One atomic database transaction spanning all repositories.

    Usage:
        with uow_factory() as uow:
            ... use uow.accounts / uow.transactions / ...
            uow.commit()

    Leaving the block without commit() rolls everything back. A crash at any
    point before commit leaves the database untouched.
    """

    accounts: AccountRepository
    transactions: TransactionRepository
    idempotency: IdempotencyRepository
    audit: AuditRepository

    @abc.abstractmethod
    def __enter__(self) -> "UnitOfWork": ...

    @abc.abstractmethod
    def __exit__(self, exc_type, exc, tb) -> None: ...

    @abc.abstractmethod
    def commit(self) -> None: ...

    @abc.abstractmethod
    def rollback(self) -> None: ...
