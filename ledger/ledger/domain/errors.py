"""Domain errors.

Every failure mode in the ledger core is expressed as a typed exception so
that the application and API layers can map them to precise, documented
error codes instead of leaking stack traces to callers.
"""

from __future__ import annotations


class LedgerError(Exception):
    """Base class for all domain errors."""

    code: str = "ledger_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidAmountError(LedgerError):
    """Raised when an amount is zero, negative, or not an integer of minor units."""

    code = "invalid_amount"


class CurrencyMismatchError(LedgerError):
    """Raised when operating across accounts/amounts of different currencies."""

    code = "currency_mismatch"


class UnbalancedTransactionError(LedgerError):
    """Raised when a transaction's debits do not equal its credits.

    This is THE core invariant of double-entry bookkeeping.
    """

    code = "unbalanced_transaction"


class AccountNotFoundError(LedgerError):
    code = "account_not_found"


class AccountAlreadyExistsError(LedgerError):
    code = "account_already_exists"


class InsufficientFundsError(LedgerError):
    """Raised when a posting would push an account below its floor (usually 0)."""

    code = "insufficient_funds"


class IdempotencyConflictError(LedgerError):
    """Same idempotency key reused with a *different* request payload."""

    code = "idempotency_conflict"


class IdempotencyInFlightError(LedgerError):
    """Same idempotency key while the original request is still executing."""

    code = "idempotency_in_flight"


class AuditChainBrokenError(LedgerError):
    """The hash chain of the audit log failed verification (tampering/corruption)."""

    code = "audit_chain_broken"


class ReconciliationMismatchError(LedgerError):
    """Stored balances disagree with balances recomputed from entries."""

    code = "reconciliation_mismatch"
