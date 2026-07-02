"""Service-layer behavior: idempotency, atomicity, validation."""

import pytest

from ledger.application.dto import CreateAccountRequest, PostTransactionRequest, TransactionLeg, TransferRequest
from ledger.domain.errors import (
    AccountAlreadyExistsError,
    AccountNotFoundError,
    CurrencyMismatchError,
    IdempotencyConflictError,
    InsufficientFundsError,
    UnbalancedTransactionError,
)


class TestAccounts:
    def test_duplicate_account_id_rejected(self, services):
        services.accounts.create_account(CreateAccountRequest("x", "X", "asset", "USD"))
        with pytest.raises(AccountAlreadyExistsError):
            services.accounts.create_account(CreateAccountRequest("x", "X again", "asset", "USD"))

    def test_get_missing_account_raises(self, services):
        with pytest.raises(AccountNotFoundError):
            services.accounts.get_account("ghost")


class TestTransfers:
    def test_transfer_moves_balance(self, funded_world):
        s = funded_world
        s.ledger.transfer(TransferRequest("alice", "bob", 2_500, "USD", "pay bob"), "k1")
        assert s.accounts.get_balance("alice").balance == 7_500
        assert s.accounts.get_balance("bob").balance == 12_500

    def test_same_key_same_payload_replays(self, funded_world):
        s = funded_world
        request = TransferRequest("alice", "bob", 1_000, "USD")
        first = s.ledger.transfer(request, "dup-key")
        second = s.ledger.transfer(request, "dup-key")
        assert second.replayed and not first.replayed
        assert second.transaction_id == first.transaction_id
        assert s.accounts.get_balance("alice").balance == 9_000  # applied ONCE

    def test_same_key_different_payload_conflicts(self, funded_world):
        s = funded_world
        s.ledger.transfer(TransferRequest("alice", "bob", 1_000, "USD"), "k")
        with pytest.raises(IdempotencyConflictError):
            s.ledger.transfer(TransferRequest("alice", "bob", 2_000, "USD"), "k")

    def test_insufficient_funds_is_atomic_no_partial_writes(self, funded_world):
        s = funded_world
        with pytest.raises(InsufficientFundsError):
            s.ledger.transfer(TransferRequest("alice", "bob", 999_999, "USD"), "k-over")
        assert s.accounts.get_balance("alice").balance == 10_000
        assert s.accounts.get_balance("bob").balance == 10_000
        assert s.reconciliation.reconcile().consistent

    def test_unknown_account_rejected(self, funded_world):
        with pytest.raises(AccountNotFoundError):
            funded_world.ledger.transfer(TransferRequest("ghost", "bob", 1, "USD"), "k-ghost")

    def test_currency_mismatch_rejected(self, funded_world):
        with pytest.raises(CurrencyMismatchError):
            funded_world.ledger.transfer(TransferRequest("alice", "bob", 1, "EUR"), "k-eur")

    def test_failed_attempt_does_not_burn_the_key(self, funded_world):
        """A rejected request stores nothing, so the caller may retry the
        SAME key with a corrected payload - exactly Stripe's behavior."""
        s = funded_world
        with pytest.raises(InsufficientFundsError):
            s.ledger.transfer(TransferRequest("alice", "bob", 999_999, "USD"), "k-retry")
        result = s.ledger.transfer(TransferRequest("alice", "bob", 100, "USD"), "k-retry")
        assert not result.replayed


class TestMultiLegTransactions:
    def test_fee_split_posts_atomically(self, funded_world):
        s = funded_world
        s.accounts.create_account(CreateAccountRequest("fees", "Fee revenue", "revenue", "USD"))
        s.ledger.post(
            PostTransactionRequest(
                legs=(
                    TransactionLeg("alice", "debit", 1_000),   # alice pays
                    TransactionLeg("bob", "credit", 970),      # bob receives
                    TransactionLeg("fees", "credit", 30),      # platform fee
                ),
                currency="USD",
                description="payment with fee",
            ),
            "k-fee",
        )
        assert s.accounts.get_balance("alice").balance == 9_000
        assert s.accounts.get_balance("bob").balance == 10_970
        assert s.accounts.get_balance("fees").balance == 30
        assert s.reconciliation.reconcile().consistent

    def test_unbalanced_legs_rejected(self, funded_world):
        with pytest.raises(UnbalancedTransactionError):
            funded_world.ledger.post(
                PostTransactionRequest(
                    legs=(TransactionLeg("alice", "debit", 100), TransactionLeg("bob", "credit", 99)),
                    currency="USD",
                ),
                "k-unbal",
            )


class TestAudit:
    def test_chain_valid_and_reconstruction_matches(self, funded_world):
        report = funded_world.audit.verify()
        assert report.chain_valid
        assert report.reconstruction_matches

    def test_tampering_is_detected(self, funded_world, db_path):
        """Simulate an attacker with raw file access (drops the immutability
        triggers, edits history). Verification must catch it."""
        import sqlite3

        conn = sqlite3.connect(db_path)
        conn.execute("DROP TRIGGER audit_no_update")
        conn.execute("UPDATE audit_log SET payload = '{\"evil\": true}' WHERE seq = 2")
        conn.commit()
        conn.close()

        report = funded_world.audit.verify()
        assert not report.chain_valid
        assert report.first_broken_seq == 2

    def test_audit_log_rejects_direct_mutation(self, funded_world, db_path):
        import sqlite3

        conn = sqlite3.connect(db_path)
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            conn.execute("UPDATE audit_log SET event_type = 'oops' WHERE seq = 1")
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            conn.execute("DELETE FROM audit_log")
        conn.close()
