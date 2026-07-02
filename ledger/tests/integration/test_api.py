"""HTTP-level integration tests: the public contract, end to end."""

import pytest
from fastapi.testclient import TestClient

from ledger.api.app import create_app


@pytest.fixture()
def client(tmp_path):
    return TestClient(create_app(str(tmp_path / "api.db")))


@pytest.fixture()
def funded_client(client):
    client.post("/v1/accounts", json={"id": "cash", "name": "Cash", "type": "asset", "currency": "USD"})
    client.post("/v1/accounts", json={"id": "alice", "name": "Alice", "type": "liability", "currency": "USD"})
    client.post("/v1/accounts", json={"id": "bob", "name": "Bob", "type": "liability", "currency": "USD"})
    client.post(
        "/v1/transfers",
        headers={"Idempotency-Key": "fund"},
        json={"debit_account_id": "cash", "credit_account_id": "alice", "amount": 10_000, "currency": "USD"},
    )
    return client


def _transfer(client, key, **overrides):
    body = {
        "debit_account_id": "alice",
        "credit_account_id": "bob",
        "amount": 1_000,
        "currency": "USD",
        "description": "test",
    }
    body.update(overrides)
    return client.post("/v1/transfers", headers={"Idempotency-Key": key}, json=body)


class TestTransferEndpoint:
    def test_created_then_replayed(self, funded_client):
        first = _transfer(funded_client, "k1")
        assert first.status_code == 201
        assert first.json()["balances_after"] == {"alice": 9_000, "bob": 1_000}

        dup = _transfer(funded_client, "k1")
        assert dup.status_code == 200
        assert dup.headers.get("Idempotency-Replayed") == "true"
        assert dup.json()["transaction_id"] == first.json()["transaction_id"]
        assert dup.json()["replayed"] is True

    def test_missing_idempotency_key_is_400(self, funded_client):
        r = funded_client.post(
            "/v1/transfers",
            json={"debit_account_id": "alice", "credit_account_id": "bob", "amount": 1, "currency": "USD"},
        )
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "missing_idempotency_key"

    def test_key_reuse_with_different_body_is_409(self, funded_client):
        assert _transfer(funded_client, "k2").status_code == 201
        conflict = _transfer(funded_client, "k2", amount=9_999)
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "idempotency_conflict"

    def test_insufficient_funds_is_422(self, funded_client):
        r = _transfer(funded_client, "k3", amount=10**9)
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "insufficient_funds"

    def test_unknown_account_is_404(self, funded_client):
        r = _transfer(funded_client, "k4", debit_account_id="ghost")
        assert r.status_code == 404

    def test_zero_amount_rejected_by_validation(self, funded_client):
        r = _transfer(funded_client, "k5", amount=0)
        assert r.status_code == 422  # pydantic gt=0


class TestMultiLegEndpoint:
    def test_fee_split(self, funded_client):
        r = funded_client.post(
            "/v1/transactions",
            headers={"Idempotency-Key": "fee1"},
            json={
                "legs": [
                    {"account_id": "alice", "direction": "debit", "amount": 1000},
                    {"account_id": "bob", "direction": "credit", "amount": 950},
                    {"account_id": "cash", "direction": "credit", "amount": 50},
                ],
                "currency": "USD",
                "description": "payment with platform fee",
            },
        )
        assert r.status_code == 201, r.text

    def test_unbalanced_is_400(self, funded_client):
        r = funded_client.post(
            "/v1/transactions",
            headers={"Idempotency-Key": "fee2"},
            json={
                "legs": [
                    {"account_id": "alice", "direction": "debit", "amount": 1000},
                    {"account_id": "bob", "direction": "credit", "amount": 999},
                ],
                "currency": "USD",
            },
        )
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "unbalanced_transaction"


class TestIntegrityEndpoints:
    def test_reconciliation_consistent(self, funded_client):
        _transfer(funded_client, "kx")
        r = funded_client.get("/v1/reconciliation").json()
        assert r["consistent"] is True
        assert r["trial_balance_debits"] == r["trial_balance_credits"]

    def test_audit_verify(self, funded_client):
        _transfer(funded_client, "ky")
        r = funded_client.get("/v1/audit/verify").json()
        assert r["chain_valid"] is True
        assert r["reconstruction_matches"] is True

    def test_audit_events_have_chained_hashes(self, funded_client):
        events = funded_client.get("/v1/audit/events").json()
        assert len(events) >= 4  # 3 accounts + funding
        for prev, curr in zip(events, events[1:]):
            assert curr["prev_hash"] == prev["hash"]

    def test_openapi_docs_available(self, client):
        assert client.get("/openapi.json").status_code == 200
