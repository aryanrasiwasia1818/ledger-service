"""Crash + retry at EVERY named crash point -> exactly-once, always.

This is the deterministic core of the correctness story:

  For each crash point P in the transfer path:
    1. Arm the injector at P and attempt a transfer (it crashes).
    2. Retry with the same idempotency key (crash-free).
    3. Assert: the transfer applied EXACTLY once, and every invariant holds.

Points before commit -> the crash left NO trace, the retry executes.
The point after commit -> the crash lost only the response; the retry
REPLAYS the stored result instead of double-charging.
"""

import pytest

from ledger.application.dto import TransferRequest
from ledger.application.fault_injection import CRASH_POINTS, SimulatedCrash
from harness.invariants import check_all


@pytest.mark.parametrize("crash_point", CRASH_POINTS)
def test_crash_then_retry_is_exactly_once(funded_world, injector, db_path, crash_point):
    services = funded_world
    request = TransferRequest("alice", "bob", 1_234, "USD", f"crash at {crash_point}")
    key = f"key-{crash_point}"

    injector.arm(crash_point)
    with pytest.raises(SimulatedCrash):
        services.ledger.transfer(request, idempotency_key=key)

    # The client never got an answer -> it retries with the same key.
    result = services.ledger.transfer(request, idempotency_key=key)

    # Applied exactly once, regardless of where the crash hit:
    assert services.accounts.get_balance("alice").balance == 10_000 - 1_234
    assert services.accounts.get_balance("bob").balance == 10_000 + 1_234

    # If the crash was after durability, the retry must be a replay:
    if crash_point == "after_commit":
        assert result.replayed

    report = check_all(services, db_path)
    assert report.ok, report.violations


@pytest.mark.parametrize("crash_point", CRASH_POINTS)
def test_crash_leaves_no_partial_state(funded_world, injector, db_path, crash_point):
    """Between the crash and the retry, the database must be either
    fully-applied (crash after commit) or fully-untouched - never partial."""
    services = funded_world
    request = TransferRequest("alice", "bob", 500, "USD")
    injector.arm(crash_point)
    with pytest.raises(SimulatedCrash):
        services.ledger.transfer(request, idempotency_key=f"partial-{crash_point}")

    alice = services.accounts.get_balance("alice").balance
    bob = services.accounts.get_balance("bob").balance
    assert (alice, bob) in {(10_000, 10_000), (9_500, 10_500)}, (
        f"partial write detected after crash at {crash_point}: alice={alice} bob={bob}"
    )
    if crash_point == "after_commit":
        assert (alice, bob) == (9_500, 10_500)
    else:
        assert (alice, bob) == (10_000, 10_000)

    report = check_all(services, db_path)
    assert report.ok, report.violations
