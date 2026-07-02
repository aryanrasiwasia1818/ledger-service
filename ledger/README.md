# Ledger — a provably-correct double-entry money-movement core

A minimal Stripe-style ledger where correctness is **proven, not assumed**:

- **Double-entry** — every transaction balances: Σ debits ≡ Σ credits, enforced at the type level (an unbalanced `Transaction` object cannot be constructed), at the service level, and at the database level.
- **Exactly-once money movement** — every money-moving request carries an `Idempotency-Key`. The idempotency record commits **in the same atomic database transaction** as the ledger writes, so duplicates, webhook re-deliveries, and crash+retry can never double-charge.
- **Atomic multi-account transactions** — N-leg fee splits, payouts, settlements: all-or-nothing.
- **Immutable, hash-chained audit log** — tamper-evident; full balance reconstruction by replaying history.
- **Reconciliation** — balances recomputed from raw entries + global trial balance, on demand.
- **A correctness harness** — deterministic fault injection at 8 named crash points, property-based tests (Hypothesis), concurrency races, and a randomized simulator that runs 100k crash/retry/duplicate/concurrency scenarios and checks 6 invariants after every one.

**Headline result** (reproducible with one command):

> 0 invariant violations across 100,000 randomized crash/retry/concurrency scenarios · exactly-once under duplicate submissions and crash+retry at every crash point · full audit reconstruction · transfer p50 ≈ 3 ms, p99 < 20 ms (SQLite, single node).

## Quick start (local)

Requirements: **Python 3.10+** and nothing else. No Docker, no database server — SQLite is embedded.

```bash
./install.sh     # one-shot setup: creates .venv, installs dependencies
./run.sh         # starts the API at http://127.0.0.1:8000
```

Open **http://127.0.0.1:8000/docs** for interactive API docs, then in a second terminal:

```bash
./scripts/demo.sh    # 2-minute guided tour: transfers, replays, fee splits, audit
```

If `./install.sh` fails on `venv` creation (some Linux distros): `sudo apt install python3-venv`, then re-run.

Manual setup, if you prefer:

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python main.py
```

## Prove the invariants yourself

```bash
.venv/bin/python -m pytest tests/ -q             # 63 tests: unit, property, crash/retry, concurrency, HTTP
.venv/bin/python -m harness.run                  # 1,000 randomized scenarios (~1 min)
.venv/bin/python -m harness.run --scenarios 100000   # the full headline run (uses all cores)
.venv/bin/python -m harness.run --seed 1337      # any run is reproducible from its seed
```

The harness exits non-zero on any violation, so it doubles as a CI merge gate.

### What the harness checks after every scenario

| # | Invariant |
|---|-----------|
| I1 | Trial balance: Σ debit entries == Σ credit entries |
| I2 | Every stored balance == balance derived from raw entries |
| I3 | Audit hash chain verifies from genesis |
| I4 | Replaying the audit log reproduces every live balance |
| I5 | Every idempotency key maps to at most one transaction |
| I6 | No floor-protected account is ever negative |

### The 8 named crash points

`before_idempotency_check → after_idempotency_check → after_balance_read → after_transaction_insert → after_balance_write → after_audit_append → before_commit → after_commit`

Crashes before commit leave **zero** trace (atomic rollback); a crash after commit loses only the response, and the retry **replays** the stored result instead of re-executing. `tests/integration/test_crash_retry.py` proves exactly-once at every point, deterministically.

## API sketch

```
POST /v1/accounts                        create an account (asset/liability/…)
GET  /v1/accounts/{id}/balance           current balance
GET  /v1/accounts/{id}/entries           every entry that ever touched it
POST /v1/transfers                       2-leg transfer      (Idempotency-Key required)
POST /v1/transactions                    N-leg atomic post   (Idempotency-Key required)
GET  /v1/transactions[/{id}]             history
GET  /v1/reconciliation                  recompute + trial balance
GET  /v1/audit/events                    the hash-chained log
GET  /v1/audit/verify                    verify chain + replay reconstruction
```

Conventions: amounts are **integers of minor units** (cents — never floats); errors are typed `{"error": {"code", "message"}}`; duplicate submissions return `200` + `Idempotency-Replayed: true` with the original response; same key + different payload → `409 idempotency_conflict`.

## Project layout

```
ledger/
  domain/            pure business objects + invariants (zero I/O)
  application/       use-case services, ports, fault-injection hooks
  infrastructure/    SQLite adapters, unit of work, schema
  api/               FastAPI app + versioned /v1 routes
harness/             invariant checker, crash simulator, CLI
tests/               unit / properties / concurrency / integration
```

Strict layering (hexagonal): dependencies point inward only; the API layer never touches SQL, the domain never touches the framework. See **[OVERVIEW.md](OVERVIEW.md)** for the plain-English explanation, design rationale, tech-stack alternatives, and workflow diagram.
