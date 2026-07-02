"""Pydantic request/response schemas for API v1.

The public contract. Everything is documented so the generated OpenAPI
(/docs) reads like an API reference, not an afterthought.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class CreateAccountBody(BaseModel):
    id: str = Field(..., min_length=1, max_length=64, description="Client-chosen stable account id, e.g. 'acct_alice'.")
    name: str = Field(..., min_length=1, max_length=256)
    type: Literal["asset", "liability", "equity", "revenue", "expense"] = Field(
        ..., description="Determines the normal-balance side. User wallets are typically 'liability'; platform cash is 'asset'."
    )
    currency: str = Field(..., min_length=3, max_length=3, description="ISO-4217 code, e.g. 'USD'.")
    allow_negative: bool = Field(False, description="Allow the balance to go below zero (settlement/clearing accounts).")


class TransferBody(BaseModel):
    debit_account_id: str = Field(..., description="Account whose debit side receives the amount.")
    credit_account_id: str = Field(..., description="Account whose credit side receives the amount.")
    amount: int = Field(..., gt=0, description="Strictly positive integer of MINOR units (cents). Never floats.")
    currency: str = Field(..., min_length=3, max_length=3)
    description: str = Field("", max_length=1024)
    metadata: dict[str, str] = Field(default_factory=dict)


class TransactionLegBody(BaseModel):
    account_id: str
    direction: Literal["debit", "credit"]
    amount: int = Field(..., gt=0, description="Minor units.")


class PostTransactionBody(BaseModel):
    legs: list[TransactionLegBody] = Field(..., min_length=2, description="Balanced set of debit/credit legs.")
    currency: str = Field(..., min_length=3, max_length=3)
    description: str = Field("", max_length=1024)
    metadata: dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


class AccountResponse(BaseModel):
    id: str
    name: str
    type: str
    currency: str
    balance: int
    allow_negative: bool
    version: int
    created_at: str


class EntryResponse(BaseModel):
    account_id: str
    direction: str
    amount: int
    currency: str


class TransactionResponse(BaseModel):
    transaction_id: str
    entries: list[EntryResponse]
    balances_after: Optional[dict[str, int]] = None
    created_at: str
    replayed: bool = Field(False, description="True if served from the idempotency store (duplicate request).")


class BalanceResponse(BaseModel):
    account_id: str
    balance: int
    currency: str
    type: str
    version: int


class ReconciliationResponse(BaseModel):
    consistent: bool
    trial_balance_debits: int
    trial_balance_credits: int
    accounts_checked: int
    mismatches: list[dict]


class AuditEventResponse(BaseModel):
    seq: int
    event_type: str
    payload: dict
    created_at: str
    prev_hash: str
    hash: str


class AuditVerifyResponse(BaseModel):
    chain_valid: bool
    events_verified: int
    reconstruction_matches: bool
    first_broken_seq: Optional[int] = None


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody
