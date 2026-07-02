"""Domain-error -> HTTP mapping.

One table, one handler: every typed domain error becomes a stable,
documented error code with the right status. No stack traces ever leak.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from ledger.domain.errors import (
    AccountAlreadyExistsError,
    AccountNotFoundError,
    AuditChainBrokenError,
    CurrencyMismatchError,
    IdempotencyConflictError,
    IdempotencyInFlightError,
    InsufficientFundsError,
    InvalidAmountError,
    LedgerError,
    ReconciliationMismatchError,
    UnbalancedTransactionError,
)

STATUS_BY_ERROR: dict[type[LedgerError], int] = {
    InvalidAmountError: 400,
    CurrencyMismatchError: 400,
    UnbalancedTransactionError: 400,
    AccountNotFoundError: 404,
    AccountAlreadyExistsError: 409,
    IdempotencyConflictError: 409,
    IdempotencyInFlightError: 409,
    InsufficientFundsError: 422,
    AuditChainBrokenError: 500,
    ReconciliationMismatchError: 500,
}


async def ledger_error_handler(_request: Request, exc: LedgerError) -> JSONResponse:
    status = STATUS_BY_ERROR.get(type(exc), 500)
    return JSONResponse(
        status_code=status,
        content={"error": {"code": exc.code, "message": exc.message}},
    )
