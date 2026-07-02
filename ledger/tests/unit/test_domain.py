"""Unit tests for the pure domain layer."""

import pytest

from ledger.domain import (
    Account,
    AccountType,
    Entry,
    EntryDirection,
    Money,
    Transaction,
    validate_balanced,
)
from ledger.domain.errors import (
    CurrencyMismatchError,
    InvalidAmountError,
    UnbalancedTransactionError,
)


class TestMoney:
    def test_addition_same_currency(self):
        assert (Money(100, "USD") + Money(50, "USD")).amount == 150

    def test_rejects_cross_currency_arithmetic(self):
        with pytest.raises(CurrencyMismatchError):
            Money(100, "USD") + Money(100, "EUR")

    def test_rejects_float_amounts(self):
        with pytest.raises(InvalidAmountError):
            Money(1.5, "USD")  # type: ignore[arg-type]

    def test_rejects_bool_amounts(self):
        with pytest.raises(InvalidAmountError):
            Money(True, "USD")  # type: ignore[arg-type]

    def test_rejects_bad_currency_code(self):
        with pytest.raises(InvalidAmountError):
            Money(100, "usd")

    def test_immutable(self):
        m = Money(100, "USD")
        with pytest.raises(AttributeError):
            m.amount = 200  # type: ignore[misc]


class TestTransactionInvariant:
    def _e(self, direction: EntryDirection, amount: int, account: str = "a") -> Entry:
        return Entry(account_id=account, direction=direction, amount=amount, currency="USD")

    def test_balanced_transaction_accepted(self):
        txn = Transaction(
            entries=(self._e(EntryDirection.DEBIT, 100, "a"), self._e(EntryDirection.CREDIT, 100, "b")),
            description="ok",
        )
        assert txn.total_debits == txn.total_credits == 100

    def test_unbalanced_transaction_cannot_exist(self):
        with pytest.raises(UnbalancedTransactionError):
            Transaction(
                entries=(self._e(EntryDirection.DEBIT, 100, "a"), self._e(EntryDirection.CREDIT, 99, "b")),
                description="broken",
            )

    def test_single_entry_rejected(self):
        with pytest.raises(UnbalancedTransactionError):
            validate_balanced([self._e(EntryDirection.DEBIT, 100)])

    def test_mixed_currency_rejected(self):
        with pytest.raises(CurrencyMismatchError):
            validate_balanced(
                [
                    self._e(EntryDirection.DEBIT, 100, "a"),
                    Entry(account_id="b", direction=EntryDirection.CREDIT, amount=100, currency="EUR"),
                ]
            )

    def test_zero_amount_entry_rejected(self):
        with pytest.raises(InvalidAmountError):
            Entry(account_id="a", direction=EntryDirection.DEBIT, amount=0, currency="USD")

    def test_negative_amount_entry_rejected(self):
        with pytest.raises(InvalidAmountError):
            Entry(account_id="a", direction=EntryDirection.DEBIT, amount=-5, currency="USD")

    def test_multi_leg_balanced(self):
        txn = Transaction(
            entries=(
                self._e(EntryDirection.DEBIT, 100, "buyer"),
                self._e(EntryDirection.CREDIT, 97, "merchant"),
                self._e(EntryDirection.CREDIT, 3, "fees"),
            ),
            description="payment with fee split",
        )
        assert txn.total_debits == 100 and txn.total_credits == 100


class TestAccountSignConventions:
    def test_asset_grows_on_debit(self):
        cash = Account(id="cash", name="Cash", type=AccountType.ASSET, currency="USD")
        assert cash.signed_delta(EntryDirection.DEBIT, 100) == 100
        assert cash.signed_delta(EntryDirection.CREDIT, 100) == -100

    def test_liability_grows_on_credit(self):
        wallet = Account(id="w", name="Wallet", type=AccountType.LIABILITY, currency="USD")
        assert wallet.signed_delta(EntryDirection.CREDIT, 100) == 100
        assert wallet.signed_delta(EntryDirection.DEBIT, 100) == -100
