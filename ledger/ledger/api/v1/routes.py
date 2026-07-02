"""API v1 routes.

Conventions (informed by Stripe's API design culture):
  * Versioned path prefix (/v1) - breaking changes mean /v2, never surprises.
  * Money-moving POSTs REQUIRE an Idempotency-Key header; retries are safe.
  * Amounts are integers of minor units, always.
  * Errors are typed: {"error": {"code", "message"}}.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Request, Response

from ledger.api import schemas
from ledger.application.dto import (
    CreateAccountRequest,
    PostTransactionRequest,
    TransactionLeg,
    TransferRequest,
)

router = APIRouter(prefix="/v1")


def _services(request: Request):
    return request.app.state.services


def _require_idempotency_key(idempotency_key: str | None) -> str:
    if not idempotency_key:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "missing_idempotency_key",
                "message": "Money-moving requests require an 'Idempotency-Key' header so retries are safe.",
            },
        )
    return idempotency_key


# -- accounts ---------------------------------------------------------------


@router.post("/accounts", response_model=schemas.AccountResponse, status_code=201, tags=["accounts"])
def create_account(body: schemas.CreateAccountBody, request: Request):
    account = _services(request).accounts.create_account(
        CreateAccountRequest(
            id=body.id,
            name=body.name,
            type=body.type,
            currency=body.currency.upper(),
            allow_negative=body.allow_negative,
        )
    )
    return _account_to_response(account)


@router.get("/accounts", response_model=list[schemas.AccountResponse], tags=["accounts"])
def list_accounts(request: Request):
    return [_account_to_response(a) for a in _services(request).accounts.list_accounts()]


@router.get("/accounts/{account_id}", response_model=schemas.AccountResponse, tags=["accounts"])
def get_account(account_id: str, request: Request):
    return _account_to_response(_services(request).accounts.get_account(account_id))


@router.get("/accounts/{account_id}/balance", response_model=schemas.BalanceResponse, tags=["accounts"])
def get_balance(account_id: str, request: Request):
    view = _services(request).accounts.get_balance(account_id)
    return schemas.BalanceResponse(**view.__dict__ if hasattr(view, "__dict__") else {
        "account_id": view.account_id, "balance": view.balance,
        "currency": view.currency, "type": view.type, "version": view.version,
    })


@router.get("/accounts/{account_id}/entries", response_model=list[schemas.EntryResponse], tags=["accounts"])
def list_account_entries(account_id: str, request: Request):
    entries = _services(request).accounts.list_account_entries(account_id)
    return [
        schemas.EntryResponse(
            account_id=e.account_id, direction=e.direction.value, amount=e.amount, currency=e.currency
        )
        for e in entries
    ]


# -- money movement ---------------------------------------------------------


@router.post("/transfers", response_model=schemas.TransactionResponse, status_code=201, tags=["money movement"])
def create_transfer(
    body: schemas.TransferBody,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    """Atomically debit one account and credit another.

    Send the same Idempotency-Key on retries: the transfer executes at most
    once, and duplicates receive the original response (`replayed: true`).
    """
    key = _require_idempotency_key(idempotency_key)
    result = _services(request).ledger.transfer(
        TransferRequest(
            debit_account_id=body.debit_account_id,
            credit_account_id=body.credit_account_id,
            amount=body.amount,
            currency=body.currency.upper(),
            description=body.description,
            metadata=body.metadata,
        ),
        idempotency_key=key,
    )
    if result.replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    return schemas.TransactionResponse(
        transaction_id=result.transaction_id,
        entries=[schemas.EntryResponse(**e) for e in result.entries],
        balances_after=result.balances_after,
        created_at=result.created_at,
        replayed=result.replayed,
    )


@router.post("/transactions", response_model=schemas.TransactionResponse, status_code=201, tags=["money movement"])
def post_transaction(
    body: schemas.PostTransactionBody,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
):
    """Post an atomic N-leg transaction (fee splits, payouts, settlements).

    The legs must balance: sum(debits) == sum(credits), one currency.
    """
    key = _require_idempotency_key(idempotency_key)
    result = _services(request).ledger.post(
        PostTransactionRequest(
            legs=tuple(TransactionLeg(l.account_id, l.direction, l.amount) for l in body.legs),
            currency=body.currency.upper(),
            description=body.description,
            metadata=body.metadata,
        ),
        idempotency_key=key,
    )
    if result.replayed:
        response.status_code = 200
        response.headers["Idempotency-Replayed"] = "true"
    return schemas.TransactionResponse(
        transaction_id=result.transaction_id,
        entries=[schemas.EntryResponse(**e) for e in result.entries],
        balances_after=result.balances_after,
        created_at=result.created_at,
        replayed=result.replayed,
    )


@router.get("/transactions", response_model=list[schemas.TransactionResponse], tags=["money movement"])
def list_transactions(request: Request, limit: int = 50, offset: int = 0):
    txns = _services(request).ledger.list_transactions(limit=min(limit, 200), offset=offset)
    return [
        schemas.TransactionResponse(
            transaction_id=t.id,
            entries=[
                schemas.EntryResponse(
                    account_id=e.account_id, direction=e.direction.value, amount=e.amount, currency=e.currency
                )
                for e in t.entries
            ],
            created_at=t.created_at.isoformat(),
        )
        for t in txns
    ]


@router.get("/transactions/{transaction_id}", response_model=schemas.TransactionResponse, tags=["money movement"])
def get_transaction(transaction_id: str, request: Request):
    t = _services(request).ledger.get_transaction(transaction_id)
    return schemas.TransactionResponse(
        transaction_id=t.id,
        entries=[
            schemas.EntryResponse(
                account_id=e.account_id, direction=e.direction.value, amount=e.amount, currency=e.currency
            )
            for e in t.entries
        ],
        created_at=t.created_at.isoformat(),
    )


# -- integrity --------------------------------------------------------------


@router.get("/reconciliation", response_model=schemas.ReconciliationResponse, tags=["integrity"])
def reconcile(request: Request):
    """Recompute every balance from raw entries and run the trial balance."""
    report = _services(request).reconciliation.reconcile()
    return schemas.ReconciliationResponse(
        consistent=report.consistent,
        trial_balance_debits=report.trial_balance_debits,
        trial_balance_credits=report.trial_balance_credits,
        accounts_checked=report.accounts_checked,
        mismatches=list(report.mismatches),
    )


@router.get("/audit/events", response_model=list[schemas.AuditEventResponse], tags=["integrity"])
def audit_events(request: Request):
    return _services(request).audit.list_events()


@router.get("/audit/verify", response_model=schemas.AuditVerifyResponse, tags=["integrity"])
def audit_verify(request: Request):
    """Verify the hash chain and replay history to reconstruct balances."""
    report = _services(request).audit.verify()
    return schemas.AuditVerifyResponse(
        chain_valid=report.chain_valid,
        events_verified=report.events_verified,
        reconstruction_matches=report.reconstruction_matches,
        first_broken_seq=report.first_broken_seq,
    )


def _account_to_response(account) -> schemas.AccountResponse:
    return schemas.AccountResponse(
        id=account.id,
        name=account.name,
        type=account.type.value,
        currency=account.currency,
        balance=account.balance,
        allow_negative=account.allow_negative,
        version=account.version,
        created_at=account.created_at.isoformat(),
    )
