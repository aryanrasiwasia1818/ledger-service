"""Shared fixtures: a fresh, isolated ledger world per test."""

import tempfile
from pathlib import Path

import pytest

from ledger.api.app import ServiceContainer, build_services
from ledger.application.dto import CreateAccountRequest
from ledger.application.fault_injection import DeterministicFaultInjector


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "test-ledger.db")


@pytest.fixture()
def injector() -> DeterministicFaultInjector:
    return DeterministicFaultInjector()


@pytest.fixture()
def services(db_path: str, injector: DeterministicFaultInjector) -> ServiceContainer:
    return build_services(db_path, injector)


@pytest.fixture()
def funded_world(services: ServiceContainer):
    """Platform cash (asset) + two funded user wallets (liabilities)."""
    from ledger.application.dto import TransferRequest

    services.accounts.create_account(CreateAccountRequest("cash", "Platform cash", "asset", "USD"))
    services.accounts.create_account(CreateAccountRequest("alice", "Alice", "liability", "USD"))
    services.accounts.create_account(CreateAccountRequest("bob", "Bob", "liability", "USD"))
    services.ledger.transfer(TransferRequest("cash", "alice", 10_000, "USD", "fund alice"), "fund_alice")
    services.ledger.transfer(TransferRequest("cash", "bob", 10_000, "USD", "fund bob"), "fund_bob")
    return services
