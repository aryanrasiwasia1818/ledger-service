"""Account entity and account-type semantics.

A ledger account has a *type* which determines its "normal balance" side,
exactly as in real double-entry accounting:

    ASSET / EXPENSE      -> debit-normal  (debits increase the balance)
    LIABILITY / EQUITY /
    REVENUE              -> credit-normal (credits increase the balance)

In a money-movement platform (Stripe-like), user wallets are LIABILITY
accounts (money the platform owes users) and the platform's cash/settlement
accounts are ASSET accounts. Getting this right is what lets the trial
balance (sum of all debits == sum of all credits) hold globally.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ledger.domain.money import Money


class AccountType(str, enum.Enum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    EXPENSE = "expense"

    @property
    def is_debit_normal(self) -> bool:
        return self in (AccountType.ASSET, AccountType.EXPENSE)


@dataclass(slots=True)
class Account:
    """A ledger account.

    ``balance`` is a *cached* signed balance in the account's normal-balance
    convention (always derivable from entries; reconciliation proves the two
    agree). ``version`` supports optimistic checks and audit ordering.
    """

    id: str
    name: str
    type: AccountType
    currency: str
    balance: int = 0  # minor units, in normal-balance convention
    allow_negative: bool = False  # e.g. platform settlement accounts may go negative
    version: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def balance_money(self) -> Money:
        return Money(self.balance, self.currency)

    def signed_delta(self, direction: "EntryDirection", amount: int) -> int:
        """Return the signed change to ``balance`` for an entry.

        Debit-normal accounts grow on debits; credit-normal accounts grow on
        credits. This single function is the only place in the codebase where
        debit/credit sign conventions are decided.
        """
        from ledger.domain.entries import EntryDirection  # local import: avoid cycle

        if self.type.is_debit_normal:
            return amount if direction is EntryDirection.DEBIT else -amount
        return amount if direction is EntryDirection.CREDIT else -amount
