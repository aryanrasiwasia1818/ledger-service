"""Application-layer DTOs (requests/results).

These are the boundary objects between the API layer and the services.
They are deliberately plain: no framework types leak into the core.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Optional


@dataclass(frozen=True, slots=True)
class CreateAccountRequest:
    id: str
    name: str
    type: str  # AccountType value
    currency: str
    allow_negative: bool = False


@dataclass(frozen=True, slots=True)
class TransferRequest:
    """A simple two-legged transfer: debit one account, credit another.

    Following double-entry convention (and systems like TigerBeetle), the
    caller names the debit side and the credit side explicitly; the balance
    effect on each account follows from its account type.
    """

    debit_account_id: str
    credit_account_id: str
    amount: int  # minor units, strictly positive
    currency: str
    description: str = ""
    metadata: dict[str, str] = field(default_factory=dict)

    def fingerprint(self) -> str:
        """Canonical hash of the payload, used to detect idempotency-key
        reuse with a *different* request body (a client bug -> 409)."""
        return _sha256_canonical(asdict(self))


@dataclass(frozen=True, slots=True)
class TransactionLeg:
    account_id: str
    direction: str  # 'debit' | 'credit'
    amount: int


@dataclass(frozen=True, slots=True)
class PostTransactionRequest:
    """An N-legged atomic transaction (payouts, fee splits, settlements).

    Must balance: sum(debit legs) == sum(credit legs). A transfer is just
    the 2-leg special case of this.
    """

    legs: tuple[TransactionLeg, ...]
    currency: str
    description: str = ""
    metadata: dict[str, str] = field(default_factory=dict)

    def fingerprint(self) -> str:
        return _sha256_canonical(
            {
                "legs": [asdict(leg) for leg in self.legs],
                "currency": self.currency,
                "description": self.description,
                "metadata": self.metadata,
            }
        )


@dataclass(frozen=True, slots=True)
class TransferResult:
    transaction_id: str
    entries: tuple[dict, ...]
    balances_after: dict[str, int]
    created_at: str
    replayed: bool = False  # True when served from the idempotency store

    def to_response_json(self) -> str:
        payload = asdict(self)
        payload.pop("replayed")  # replay-ness is per-request, not stored
        return json.dumps(payload, sort_keys=True)

    @staticmethod
    def from_response_json(raw: str, replayed: bool) -> "TransferResult":
        data = json.loads(raw)
        return TransferResult(
            transaction_id=data["transaction_id"],
            entries=tuple(data["entries"]),
            balances_after=data["balances_after"],
            created_at=data["created_at"],
            replayed=replayed,
        )


@dataclass(frozen=True, slots=True)
class AccountBalanceView:
    account_id: str
    balance: int
    currency: str
    type: str
    version: int


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    consistent: bool
    trial_balance_debits: int
    trial_balance_credits: int
    accounts_checked: int
    mismatches: tuple[dict, ...]


@dataclass(frozen=True, slots=True)
class AuditVerificationReport:
    chain_valid: bool
    events_verified: int
    reconstruction_matches: bool
    first_broken_seq: Optional[int] = None


def _sha256_canonical(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
