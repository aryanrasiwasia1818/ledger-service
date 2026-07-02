"""Application services: the use-cases of the ledger.

Design notes
------------
* Services receive a *unit-of-work factory* and a *fault injector* by
  constructor injection (Dependency Inversion). They never touch SQL.
* ``LedgerService.post()`` is the single write path for money movement.
  Exactly-once is achieved by one rule: **the idempotency record and the
  ledger writes commit in the same atomic transaction.** A crash before
  commit leaves nothing; a crash after commit leaves everything including
  the stored response, so a retry replays instead of re-executing.
* Every ``fault_injector.check("...")`` call is a named crash point the
  correctness harness uses to prove the above.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable, Optional

from ledger.application.dto import (
    AccountBalanceView,
    AuditVerificationReport,
    CreateAccountRequest,
    PostTransactionRequest,
    ReconciliationReport,
    TransactionLeg,
    TransferRequest,
    TransferResult,
)
from ledger.application.fault_injection import FaultInjector
from ledger.application.ports import IdempotencyRecord, UnitOfWork
from ledger.domain import Account, AccountType, Entry, EntryDirection, Transaction
from ledger.domain.errors import (
    AccountAlreadyExistsError,
    AccountNotFoundError,
    CurrencyMismatchError,
    IdempotencyConflictError,
    InsufficientFundsError,
)
from ledger.infrastructure.repositories import SqliteAuditRepository

UowFactory = Callable[[], UnitOfWork]


class AccountService:
    def __init__(self, uow_factory: UowFactory) -> None:
        self._uow_factory = uow_factory

    def create_account(self, request: CreateAccountRequest) -> Account:
        account = Account(
            id=request.id,
            name=request.name,
            type=AccountType(request.type),
            currency=request.currency,
            allow_negative=request.allow_negative,
        )
        with self._uow_factory() as uow:
            if uow.accounts.get(account.id) is not None:
                raise AccountAlreadyExistsError(f"Account {account.id!r} already exists")
            uow.accounts.add(account)
            uow.audit.append(
                "account_created",
                json.dumps(
                    {
                        "account_id": account.id,
                        "name": account.name,
                        "type": account.type.value,
                        "currency": account.currency,
                        "allow_negative": account.allow_negative,
                    },
                    sort_keys=True,
                ),
            )
            uow.commit()
        return account

    def get_account(self, account_id: str) -> Account:
        with self._uow_factory() as uow:
            account = uow.accounts.get(account_id)
        if account is None:
            raise AccountNotFoundError(f"No account {account_id!r}")
        return account

    def get_balance(self, account_id: str) -> AccountBalanceView:
        account = self.get_account(account_id)
        return AccountBalanceView(
            account_id=account.id,
            balance=account.balance,
            currency=account.currency,
            type=account.type.value,
            version=account.version,
        )

    def list_accounts(self) -> list[Account]:
        with self._uow_factory() as uow:
            return uow.accounts.list_all()

    def list_account_entries(self, account_id: str) -> list[Entry]:
        with self._uow_factory() as uow:
            if uow.accounts.get(account_id) is None:
                raise AccountNotFoundError(f"No account {account_id!r}")
            return uow.transactions.list_entries_for_account(account_id)


class LedgerService:
    """The single write path for money movement, with exactly-once semantics."""

    def __init__(self, uow_factory: UowFactory, fault_injector: Optional[FaultInjector] = None) -> None:
        self._uow_factory = uow_factory
        self._fi = fault_injector or FaultInjector()

    # -- public API ---------------------------------------------------------

    def transfer(self, request: TransferRequest, idempotency_key: str) -> TransferResult:
        """Two-legged transfer = the 2-leg special case of post()."""
        txn_request = PostTransactionRequest(
            legs=(
                TransactionLeg(request.debit_account_id, EntryDirection.DEBIT.value, request.amount),
                TransactionLeg(request.credit_account_id, EntryDirection.CREDIT.value, request.amount),
            ),
            currency=request.currency,
            description=request.description,
            metadata=request.metadata,
        )
        return self.post(txn_request, idempotency_key, fingerprint=request.fingerprint())

    def post(
        self,
        request: PostTransactionRequest,
        idempotency_key: str,
        fingerprint: Optional[str] = None,
    ) -> TransferResult:
        """Atomically post a balanced N-leg transaction, exactly once per key."""
        fingerprint = fingerprint or request.fingerprint()
        self._fi.check("before_idempotency_check")

        with self._uow_factory() as uow:
            # 1. Idempotency gate - inside the transaction, so the read and
            #    the eventual insert of the key are serialized together.
            existing = uow.idempotency.get(idempotency_key)
            self._fi.check("after_idempotency_check")
            if existing is not None:
                if existing.request_hash != fingerprint:
                    raise IdempotencyConflictError(
                        f"Idempotency key {idempotency_key!r} was already used with a different payload"
                    )
                return TransferResult.from_response_json(existing.response_json, replayed=True)

            # 2. Load accounts in deterministic order (deadlock discipline).
            account_ids = [leg.account_id for leg in request.legs]
            accounts = uow.accounts.get_many_for_update(account_ids)
            self._fi.check("after_balance_read")
            for account_id in account_ids:
                if account_id not in accounts:
                    raise AccountNotFoundError(f"No account {account_id!r}")
            for account in accounts.values():
                if account.currency != request.currency:
                    raise CurrencyMismatchError(
                        f"Account {account.id!r} is {account.currency}, transaction is {request.currency}"
                    )

            # 3. Build the domain transaction - the Transaction constructor
            #    itself rejects unbalanced/degenerate entry sets.
            transaction = Transaction(
                entries=tuple(
                    Entry(
                        account_id=leg.account_id,
                        direction=EntryDirection(leg.direction),
                        amount=leg.amount,
                        currency=request.currency,
                    )
                    for leg in request.legs
                ),
                description=request.description,
                metadata=tuple(sorted(request.metadata.items())),
            )

            # 4. Apply balance deltas; enforce the non-negative floor.
            new_balances: dict[str, int] = {}
            for account_id in sorted(accounts):
                account = accounts[account_id]
                delta = sum(
                    account.signed_delta(e.direction, e.amount)
                    for e in transaction.entries
                    if e.account_id == account_id
                )
                new_balance = account.balance + delta
                if new_balance < 0 and not account.allow_negative:
                    raise InsufficientFundsError(
                        f"Account {account_id!r} balance would become {new_balance}"
                    )
                new_balances[account_id] = new_balance

            uow.transactions.add(transaction)
            self._fi.check("after_transaction_insert")

            for account_id in sorted(new_balances):
                uow.accounts.update_balance(
                    account_id, new_balances[account_id], accounts[account_id].version + 1
                )
            self._fi.check("after_balance_write")

            # 5. Audit event (hash-chained, same transaction).
            uow.audit.append(
                "transaction_posted",
                json.dumps(
                    {
                        "transaction_id": transaction.id,
                        "description": transaction.description,
                        "currency": transaction.currency,
                        "entries": [
                            {
                                "account_id": e.account_id,
                                "direction": e.direction.value,
                                "amount": e.amount,
                            }
                            for e in transaction.entries
                        ],
                        "balances_after": new_balances,
                        "idempotency_key": idempotency_key,
                    },
                    sort_keys=True,
                ),
            )
            self._fi.check("after_audit_append")

            result = TransferResult(
                transaction_id=transaction.id,
                entries=tuple(
                    {
                        "account_id": e.account_id,
                        "direction": e.direction.value,
                        "amount": e.amount,
                        "currency": e.currency,
                    }
                    for e in transaction.entries
                ),
                balances_after=new_balances,
                created_at=transaction.created_at.isoformat(),
            )

            # 6. THE exactly-once move: idempotency record + ledger writes
            #    become durable in one atomic commit.
            uow.idempotency.put(
                IdempotencyRecord(
                    key=idempotency_key,
                    request_hash=fingerprint,
                    response_json=result.to_response_json(),
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
            )
            self._fi.check("before_commit")
            uow.commit()

        self._fi.check("after_commit")
        return result

    def get_transaction(self, transaction_id: str) -> Transaction:
        with self._uow_factory() as uow:
            transaction = uow.transactions.get(transaction_id)
        if transaction is None:
            raise AccountNotFoundError(f"No transaction {transaction_id!r}")
        return transaction

    def list_transactions(self, limit: int = 50, offset: int = 0) -> list[Transaction]:
        with self._uow_factory() as uow:
            return uow.transactions.list_transactions(limit, offset)


class ReconciliationService:
    """Proves stored state and derived state agree.

    Two independent checks:
      1. Trial balance: sum of all debit entries == sum of all credit entries.
      2. Per-account: cached balance == balance recomputed from raw entries.
    """

    def __init__(self, uow_factory: UowFactory) -> None:
        self._uow_factory = uow_factory

    def reconcile(self) -> ReconciliationReport:
        with self._uow_factory() as uow:
            accounts = uow.accounts.list_all()
            derived: dict[str, int] = {a.id: 0 for a in accounts}
            total_debits = 0
            total_credits = 0
            by_id = {a.id: a for a in accounts}

            for entry in uow.transactions.iter_all_entries():
                account = by_id[entry.account_id]
                derived[entry.account_id] += account.signed_delta(entry.direction, entry.amount)
                if entry.direction is EntryDirection.DEBIT:
                    total_debits += entry.amount
                else:
                    total_credits += entry.amount

            mismatches = tuple(
                {
                    "account_id": a.id,
                    "stored_balance": a.balance,
                    "derived_balance": derived[a.id],
                }
                for a in accounts
                if a.balance != derived[a.id]
            )

        return ReconciliationReport(
            consistent=(not mismatches) and total_debits == total_credits,
            trial_balance_debits=total_debits,
            trial_balance_credits=total_credits,
            accounts_checked=len(accounts),
            mismatches=mismatches,
        )


class AuditService:
    """Verifies the audit log's hash chain and replays it to reconstruct state."""

    def __init__(self, uow_factory: UowFactory) -> None:
        self._uow_factory = uow_factory

    def list_events(self) -> list[dict]:
        with self._uow_factory() as uow:
            return list(uow.audit.iter_events())

    def verify(self) -> AuditVerificationReport:
        with self._uow_factory() as uow:
            prev_hash = "0" * 64
            count = 0
            first_broken: Optional[int] = None

            for event in uow.audit.iter_events():
                # payload was stored as canonical (sorted-keys) JSON; re-canonicalize:
                canonical_payload = json.dumps(event["payload"], sort_keys=True)
                expected = SqliteAuditRepository.compute_hash(
                    prev_hash, event["event_type"], canonical_payload, event["created_at"]
                )
                if event["prev_hash"] != prev_hash or event["hash"] != expected:
                    first_broken = event["seq"]
                    break
                prev_hash = event["hash"]
                count += 1

            reconstruction_ok = first_broken is None and self._reconstruct_and_compare(uow)

        return AuditVerificationReport(
            chain_valid=first_broken is None,
            events_verified=count,
            reconstruction_matches=reconstruction_ok,
            first_broken_seq=first_broken,
        )

    def _reconstruct_and_compare(self, uow: UnitOfWork) -> bool:
        """Replay every audit event from genesis and check the reconstructed
        world matches the live tables - 'full audit reconstruction'."""
        reconstructed: dict[str, dict] = {}
        for event in uow.audit.iter_events():
            payload = event["payload"]
            if event["event_type"] == "account_created":
                reconstructed[payload["account_id"]] = {
                    "type": AccountType(payload["type"]),
                    "balance": 0,
                }
            elif event["event_type"] == "transaction_posted":
                for entry in payload["entries"]:
                    account = reconstructed[entry["account_id"]]
                    direction = EntryDirection(entry["direction"])
                    sign = (
                        1
                        if (account["type"].is_debit_normal) == (direction is EntryDirection.DEBIT)
                        else -1
                    )
                    account["balance"] += sign * entry["amount"]

        live = {a.id: a.balance for a in uow.accounts.list_all()}
        rebuilt = {aid: data["balance"] for aid, data in reconstructed.items()}
        return live == rebuilt
