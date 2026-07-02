"""Concurrency: many threads, shared accounts, racing duplicates.

SQLite serializes writers (BEGIN IMMEDIATE), so these tests prove the
*application* logic is race-free on top of that: no lost updates, no
double-applied keys, conservation of money across any interleaving.
"""

import threading

from ledger.application.dto import CreateAccountRequest, TransferRequest
from ledger.domain.errors import LedgerError
from harness.invariants import check_all


def test_concurrent_transfers_conserve_money(services, db_path):
    services.accounts.create_account(CreateAccountRequest("cash", "Cash", "asset", "USD"))
    wallets = [f"w{i}" for i in range(4)]
    for w in wallets:
        services.accounts.create_account(CreateAccountRequest(w, w, "liability", "USD"))
        services.ledger.transfer(TransferRequest("cash", w, 25_000, "USD"), f"fund_{w}")

    total_before = sum(services.accounts.get_balance(w).balance for w in wallets)
    errors: list[Exception] = []

    def worker(worker_id: int) -> None:
        for i in range(15):
            src = wallets[(worker_id + i) % 4]
            dst = wallets[(worker_id + i + 1) % 4]
            try:
                services.ledger.transfer(
                    TransferRequest(src, dst, 100 + worker_id, "USD"),
                    idempotency_key=f"w{worker_id}-op{i}",
                )
            except LedgerError:
                pass  # overdraft rejections are legal outcomes
            except Exception as exc:  # noqa: BLE001 - anything else is a bug
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    total_after = sum(services.accounts.get_balance(w).balance for w in wallets)
    assert total_after == total_before  # money neither created nor destroyed

    report = check_all(services, db_path)
    assert report.ok, report.violations


def test_racing_duplicates_apply_exactly_once(services, db_path):
    """N threads race the SAME (key, payload): exactly one execution wins;
    everyone gets the same transaction back."""
    services.accounts.create_account(CreateAccountRequest("cash", "Cash", "asset", "USD"))
    services.accounts.create_account(CreateAccountRequest("a", "A", "liability", "USD"))
    services.accounts.create_account(CreateAccountRequest("b", "B", "liability", "USD"))
    services.ledger.transfer(TransferRequest("cash", "a", 50_000, "USD"), "fund")

    request = TransferRequest("a", "b", 777, "USD", "raced payment")
    results, errors = [], []
    barrier = threading.Barrier(10)

    def submit() -> None:
        barrier.wait()  # maximize the race
        try:
            results.append(services.ledger.transfer(request, idempotency_key="raced-key"))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=submit) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    assert services.accounts.get_balance("b").balance == 777  # exactly once
    assert len({r.transaction_id for r in results}) == 1
    assert sum(1 for r in results if not r.replayed) == 1  # one true execution

    report = check_all(services, db_path)
    assert report.ok, report.violations
