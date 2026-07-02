"""Property-based tests (Hypothesis): the invariants hold for ALL inputs,
not just the ones we thought of.

Hypothesis generates hundreds of randomized cases per property and, on
failure, shrinks to the minimal counterexample - which is why property
testing finds the bugs example-based tests miss.
"""

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ledger.api.app import build_services
from ledger.application.dto import CreateAccountRequest, PostTransactionRequest, TransactionLeg, TransferRequest
from ledger.domain import Entry, EntryDirection, Transaction
from ledger.domain.errors import LedgerError, UnbalancedTransactionError
from harness.invariants import check_all

# ---------------------------------------------------------------------------
# Pure-domain properties (no I/O -> thousands of cases, instantly)
# ---------------------------------------------------------------------------

amounts = st.integers(min_value=1, max_value=10**12)


@given(debit=amounts, credit=amounts)
def test_only_balanced_transactions_can_exist(debit, credit):
    """For ALL (debit, credit) pairs: construction succeeds iff they're equal."""
    entries = (
        Entry("a", EntryDirection.DEBIT, debit, "USD"),
        Entry("b", EntryDirection.CREDIT, credit, "USD"),
    )
    if debit == credit:
        assert Transaction(entries=entries, description="x").total_debits == debit
    else:
        with pytest.raises(UnbalancedTransactionError):
            Transaction(entries=entries, description="x")


@given(st.lists(amounts, min_size=1, max_size=8))
def test_any_fee_split_balances(parts):
    """A debit split into arbitrarily many credit legs always balances."""
    total = sum(parts)
    entries = (Entry("payer", EntryDirection.DEBIT, total, "USD"),) + tuple(
        Entry(f"recipient_{i}", EntryDirection.CREDIT, p, "USD") for i, p in enumerate(parts)
    )
    txn = Transaction(entries=entries, description="split")
    assert txn.total_debits == txn.total_credits == total


# ---------------------------------------------------------------------------
# Stateful system properties: random op sequences against a real database
# ---------------------------------------------------------------------------

op_strategy = st.lists(
    st.tuples(
        st.sampled_from(["transfer", "duplicate", "overdraft_attempt", "multi_leg"]),
        st.integers(min_value=0, max_value=2),  # src account index
        st.integers(min_value=0, max_value=2),  # dst account index
        st.integers(min_value=1, max_value=20_000),  # amount
    ),
    min_size=1,
    max_size=30,
)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(ops=op_strategy)
def test_invariants_hold_for_all_operation_sequences(ops, tmp_path_factory):
    """THE property: for ALL sequences of transfers, duplicates, overdraft
    attempts, and multi-leg posts - balances reconcile, the trial balance
    holds, the audit chain verifies, and no key applies twice."""
    db_path = str(tmp_path_factory.mktemp("prop") / "ledger.db")
    services = build_services(db_path)

    wallets = ["w0", "w1", "w2"]
    services.accounts.create_account(CreateAccountRequest("cash", "Cash", "asset", "USD"))
    for w in wallets:
        services.accounts.create_account(CreateAccountRequest(w, w, "liability", "USD"))
        services.ledger.transfer(TransferRequest("cash", w, 50_000, "USD"), f"fund_{w}")

    for i, (kind, src_i, dst_i, amount) in enumerate(ops):
        src, dst = wallets[src_i], wallets[dst_i % 3]
        if src == dst:
            dst = wallets[(dst_i + 1) % 3]
        key = f"op_{i}"
        try:
            if kind == "transfer":
                services.ledger.transfer(TransferRequest(src, dst, amount, "USD"), key)
            elif kind == "duplicate":
                request = TransferRequest(src, dst, amount, "USD")
                services.ledger.transfer(request, key)
                services.ledger.transfer(request, key)  # exact duplicate
                services.ledger.transfer(request, key)  # and again
            elif kind == "overdraft_attempt":
                services.ledger.transfer(TransferRequest(src, dst, 10**12, "USD"), key)
            elif kind == "multi_leg":
                third = wallets[(src_i + dst_i + 1) % 3]
                if third in (src, dst):
                    third = next(w for w in wallets if w not in (src, dst))
                half, rest = amount // 2, amount - amount // 2
                if half > 0:
                    services.ledger.post(
                        PostTransactionRequest(
                            legs=(
                                TransactionLeg(src, "debit", amount),
                                TransactionLeg(dst, "credit", half),
                                TransactionLeg(third, "credit", rest),
                            ),
                            currency="USD",
                        ),
                        key,
                    )
        except LedgerError:
            pass  # rejections are fine - partial writes are not

        report = check_all(services, db_path)
        assert report.ok, f"after op {i} ({kind}): {report.violations}"


@settings(max_examples=25, deadline=None)
@given(
    amount=st.integers(min_value=1, max_value=10_000),
    n_duplicates=st.integers(min_value=2, max_value=6),
)
def test_n_duplicates_apply_exactly_once(amount, n_duplicates, tmp_path_factory):
    """For ALL amounts and duplicate counts: N submissions, 1 application."""
    db_path = str(tmp_path_factory.mktemp("dup") / "ledger.db")
    services = build_services(db_path)
    services.accounts.create_account(CreateAccountRequest("cash", "Cash", "asset", "USD"))
    services.accounts.create_account(CreateAccountRequest("w", "W", "liability", "USD"))
    services.ledger.transfer(TransferRequest("cash", "w", 100_000, "USD"), "fund")
    services.accounts.create_account(CreateAccountRequest("v", "V", "liability", "USD"))

    request = TransferRequest("w", "v", amount, "USD")
    results = [services.ledger.transfer(request, "the-key") for _ in range(n_duplicates)]

    assert services.accounts.get_balance("v").balance == amount  # once!
    assert len({r.transaction_id for r in results}) == 1
    assert [r.replayed for r in results] == [False] + [True] * (n_duplicates - 1)
