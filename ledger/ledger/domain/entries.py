"""Entries and Transactions - the heart of double-entry.

A ``Transaction`` is an atomic set of ``Entry`` rows. The constructor
*refuses to build* an unbalanced or degenerate transaction, so an invalid
transaction cannot exist as an object anywhere in the system, let alone
reach the database. This is "make illegal states unrepresentable" applied
to money.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Sequence

from ledger.domain.errors import (
    CurrencyMismatchError,
    InvalidAmountError,
    UnbalancedTransactionError,
)


class EntryDirection(str, enum.Enum):
    DEBIT = "debit"
    CREDIT = "credit"


@dataclass(frozen=True, slots=True)
class Entry:
    """One leg of a transaction: a debit or credit against one account."""

    account_id: str
    direction: EntryDirection
    amount: int  # strictly positive, minor units
    currency: str

    def __post_init__(self) -> None:
        if not isinstance(self.amount, int) or isinstance(self.amount, bool) or self.amount <= 0:
            raise InvalidAmountError(
                f"Entry amount must be a strictly positive integer, got {self.amount!r}"
            )


@dataclass(frozen=True, slots=True)
class Transaction:
    """A balanced, atomic group of entries.

    Invariants enforced at construction time:
      1. At least two entries.
      2. All entries share one currency.
      3. Sum of debit amounts == sum of credit amounts (exactly).
    """

    entries: tuple[Entry, ...]
    description: str
    id: str = field(default_factory=lambda: f"txn_{uuid.uuid4().hex}")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        validate_balanced(self.entries)

    @property
    def currency(self) -> str:
        return self.entries[0].currency

    @property
    def total_debits(self) -> int:
        return sum(e.amount for e in self.entries if e.direction is EntryDirection.DEBIT)

    @property
    def total_credits(self) -> int:
        return sum(e.amount for e in self.entries if e.direction is EntryDirection.CREDIT)


def validate_balanced(entries: Sequence[Entry]) -> None:
    """Raise unless ``entries`` form a legal double-entry transaction."""
    if len(entries) < 2:
        raise UnbalancedTransactionError(
            f"A transaction needs at least 2 entries (a debit and a credit), got {len(entries)}"
        )

    currencies = {e.currency for e in entries}
    if len(currencies) != 1:
        raise CurrencyMismatchError(
            f"All entries in a transaction must share one currency, got {sorted(currencies)}"
        )

    debits = sum(e.amount for e in entries if e.direction is EntryDirection.DEBIT)
    credits = sum(e.amount for e in entries if e.direction is EntryDirection.CREDIT)
    if debits != credits:
        raise UnbalancedTransactionError(
            f"Transaction is unbalanced: debits={debits} credits={credits}"
        )
