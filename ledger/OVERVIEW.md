# Ledger — Plain-English Overview

This document explains the project in simple terms: what it does, how it works end to end, who it's for, why each technology was chosen, and how everything fits together (diagram at the end).

## 1. What this project does

Imagine a bank's book of record. Every time money moves, the book must answer three questions perfectly, forever: *where did it come from, where did it go, and did it happen exactly once?*

This project is that book, as software. It is a **ledger service**: a small server that tracks accounts and moves money between them. It is built the same way real payment companies (Stripe, banks, wallets) build theirs:

- **Double-entry**: money is never just "added" or "removed". Every movement is recorded twice — once as a *debit* on one account and once as a *credit* on another. The two sides must always be equal, so money can never appear from nowhere or vanish.
- **Exactly-once**: if a client sends the same request twice (bad network, double-click, webhook re-delivery, a crash mid-request followed by a retry), the money moves **once**. Not zero times, not twice.
- **Tamper-evident history**: every event is written to an append-only audit log where each record is cryptographically chained to the previous one. Change one byte of history and verification fails.
- **Self-checking**: at any moment you can ask the system to re-derive every balance from raw history and prove the books still balance.

What makes it different from a typical portfolio project is the **correctness harness**: a test system that deliberately crashes the service at 8 specific points mid-transfer, retries, races threads against each other, and replays duplicates — a hundred thousand randomized times — and mathematically checks after every scenario that none of the guarantees broke. The guarantees aren't claimed; they're demonstrated, reproducibly, from a single random seed.

## 2. How it works, end to end

### The building blocks

An **account** has an id, a currency, and a type. The type matters: *asset* accounts (like the platform's cash) grow when debited; *liability* accounts (like a user's wallet — money the platform owes the user) grow when credited. This mirrors real accounting and is what makes the global "trial balance" check possible.

An **entry** is one half of a movement: "debit wallet_alice 500" or "credit wallet_bob 500". Amounts are always whole numbers of the smallest currency unit (cents), never decimals — computers cannot store 0.1 exactly, and a ledger that rounds is a ledger that lies.

A **transaction** is a group of entries that must balance: total debits = total credits. The code literally cannot construct an unbalanced transaction object — it throws before the object exists. A simple transfer is a 2-entry transaction; a "customer pays $10.00, merchant gets $9.70, platform keeps $0.30 fee" is a single atomic 3-entry transaction.

### The life of a transfer (the happy path)

1. A client calls `POST /v1/transfers` with the debit account, credit account, amount — and an **Idempotency-Key** header (any unique string the client picks, e.g. `order-8213-attempt`). Requests without a key are refused: retries would not be safe.
2. The service opens **one atomic database transaction** and takes the writer lock.
3. It checks: *have I seen this idempotency key before?* (More on this below.)
4. It loads the two accounts (always in sorted order — a discipline that prevents deadlocks on bigger databases), checks they exist, currencies match, and the sender has enough money.
5. It builds the balanced double-entry transaction, writes the transaction, its entries, and the updated balances.
6. It appends a record to the hash-chained audit log.
7. It stores the idempotency key **together with the full response it is about to return**.
8. It commits. Only now does anything become real — steps 4–7 all become durable at the same instant, or not at all.
9. The client gets the response: transaction id, entries, new balances.

### Every failure case, and what happens

- **The request is invalid** (unknown account, wrong currency, zero/negative amount, unbalanced legs): the service throws a typed error, the database transaction rolls back, and *nothing* is written. The client gets a clear error code like `insufficient_funds` (422) or `unbalanced_transaction` (400). The idempotency key is *not* burned — the client can fix the payload and retry with the same key.
- **The sender doesn't have enough money**: same as above — atomic rejection, no partial writes. Accounts that legitimately go negative (a settlement account) can be created with `allow_negative: true`.
- **The process crashes anywhere before commit** (steps 2–7): the database transaction was never committed, so the crash leaves zero trace. The client got no response, retries with the same key, and the retry executes normally. Result: applied once.
- **The process crashes after commit but before the response is sent** (the nastiest case): the money *did* move, but the client doesn't know. The client retries with the same key. Step 3 now finds the stored key and returns the **original stored response** without executing anything. Result: applied once. This is why the key and the response commit atomically with the money movement — if they were stored separately, there would always be a window where a crash causes a double-charge.
- **The same request arrives twice** (duplicate webhook, double-click): the second one hits step 3, matches the stored key *and* the stored request fingerprint, and gets the original response back with a `replayed: true` flag and HTTP 200 (instead of 201). No second movement.
- **The same key arrives with a different payload**: that's a client bug. The fingerprint doesn't match, and the service refuses with `409 idempotency_conflict` rather than guessing.
- **Two requests race concurrently with the same key**: the database serializes writers, so one of them executes and the other finds the stored record and replays it. Exactly one execution — proven by a 10-thread barrier-race test.
- **Someone tampers with history**: the audit table has database triggers that reject any UPDATE or DELETE. Even if an attacker edits the file directly with raw SQL, each audit record's hash covers the previous record's hash, so `GET /v1/audit/verify` pinpoints the first broken record.

### The self-checks

- `GET /v1/reconciliation` re-derives every account balance from the raw entries and compares with the stored balances, and checks the global trial balance (all debits ever == all credits ever).
- `GET /v1/audit/verify` walks the hash chain from the first event and then *replays the entire history* to reconstruct all balances from scratch, comparing them to the live ones.

### The correctness harness

The harness (`harness/`) builds thousands of miniature worlds. In each one it randomly mixes: normal transfers, transfers that crash at a randomly chosen crash point and are retried, duplicate submissions, concurrent thread bursts (including duplicate-key races), and invalid requests. After each world it checks six invariants (trial balance, balance honesty, chain integrity, replay reconstruction, exactly-once per key, no overdrafts). Everything is seeded, so any failure is reproducible from two numbers. It runs on all CPU cores and exits non-zero on any violation, making it a CI gate.

## 3. Use cases and target users

The pattern in this repo is the core of: digital wallets and stored-value accounts (fintech apps, neobanks), marketplace platforms that split payments between sellers and fees (Stripe Connect-style), internal "money movement" services at payment companies, loyalty-points and credits systems (same correctness needs, lower stakes), and any system where an operation must survive retries without double-applying — the idempotency machinery is domain-agnostic.

Target users are backend engineers building or evaluating money-movement systems, and — candidly — engineering interviewers: the project is deliberately shaped around the things payment companies probe for (debits=credits, idempotency, exactly-once, crash recovery, API design).

## 4. Tech stack: what, why, and the alternatives

**Python 3.10+** — the whole point of this project is *readable correctness*: a reviewer should be able to audit the exactly-once logic in one sitting. Python plus type hints reads closest to pseudocode, and it has the strongest property-based testing tool in any ecosystem (Hypothesis). *Alternatives:* Go — better raw concurrency and a single static binary, but weaker property-testing tools and more ceremony per idea; Java/Kotlin — great for large teams, heavyweight for a core meant to be read in an afternoon; Rust — the type system helps correctness, but the audience for reviewing it shrinks dramatically.

**SQLite (embedded)** — real ACID transactions and real WAL-based durability with **zero setup**: clone, `./install.sh`, running. Its single-writer model gives serializable writes — the strongest isolation — for free, which keeps the correctness argument honest and short. *Alternatives:* PostgreSQL — the production choice (true multi-writer concurrency, row locks, `SERIALIZABLE`), deliberately skipped so local setup is instant with no Docker; the repository/unit-of-work layer is the seam where a Postgres adapter would drop in without touching a single service line. Redis/Mongo — no multi-key ACID transactions in the way a ledger needs; wrong tool. An ORM (SQLAlchemy) — hides the exact transaction boundaries this project exists to showcase; raw SQL keeps `BEGIN IMMEDIATE`...`COMMIT` visible and auditable.

**FastAPI + Pydantic** — request validation declared on the schema (amounts `> 0`, enum-checked directions) and an auto-generated OpenAPI page at `/docs`, which fits the "the API is a product" philosophy. *Alternatives:* Flask — fine, but validation and docs become hand-rolled; Django — a full-stack framework for what is a single-purpose core service.

**Hypothesis + pytest** — property-based testing states laws ("for *all* debit/credit pairs, construction succeeds iff they're equal") and the tool hunts for counterexamples and shrinks them to minimal form. *Alternatives:* example-based tests only — they check the cases you thought of, and money bugs live in the cases you didn't; Jepsen-style external chaos tooling — the right idea at distributed-systems scale, vast overkill for a single-node core, and the in-process fault injector gives determinism Jepsen can't.

**Hand-rolled fault injection + simulator** — the crash points must live *inside* the transfer path with named, stable identities to make failures reproducible from a seed; no off-the-shelf library does this for application-level crash semantics. *Alternative:* `pytest` monkey-patching per test — works for one-off tests, but doesn't compose into a 100k-scenario randomized campaign.

**Custom idempotency implementation** — this *is* the project; using a middleware plugin would demonstrate nothing. The design (key + request fingerprint + stored response, committed atomically with the writes) mirrors how Stripe describes its own implementation publicly.

## 5. Workflow diagram

The full life of a money-moving request, including every failure path:

```mermaid
flowchart TD
    A[Client sends POST /v1/transfers\nwith Idempotency-Key] --> B{Key header\npresent?}
    B -- no --> B1[400 missing_idempotency_key]
    B -- yes --> C[BEGIN atomic DB transaction\nacquire writer lock]
    C --> D{Key already\nstored?}
    D -- "yes, same payload" --> D1[Return ORIGINAL stored response\n200 + replayed:true - no re-execution]
    D -- "yes, different payload" --> D2[409 idempotency_conflict\nrollback - nothing written]
    D -- no --> E[Load accounts in sorted order]
    E --> F{Valid? accounts exist,\ncurrency matches,\nsufficient funds}
    F -- no --> F1[Typed error 4xx\nROLLBACK - zero partial writes\nkey NOT burned, client may retry]
    F -- yes --> G[Build balanced double-entry transaction\nconstructor rejects if debits != credits]
    G --> H[Write transaction + entries\nupdate account balances]
    H --> I[Append hash-chained audit event]
    I --> J[Store idempotency key +\nfull response payload]
    J --> K[COMMIT - everything becomes\ndurable at one instant]
    K --> L[201: transaction id, entries,\nnew balances]

    subgraph CRASH [crash at any point - the harness injects these]
        X1[Crash BEFORE commit\n=> rollback, zero trace\n=> retry re-executes] 
        X2[Crash AFTER commit\n=> money moved, response lost\n=> retry hits the key store and REPLAYS]
    end
    C -.-> X1
    K -.-> X2
    X1 -.-> A
    X2 -.-> A

    L --> M[Anyone, anytime:\nGET /v1/reconciliation - rebuild balances from entries\nGET /v1/audit/verify - verify chain + replay history]
```

Same flow as ASCII, for viewers without Mermaid:

```
 client ──POST /v1/transfers + Idempotency-Key──►  API (/v1)
                                                     │
                                    ┌────────────────▼─────────────────┐
                                    │  BEGIN atomic DB transaction     │
                                    │  1. key seen before?             │
                                    │     ├─ same payload → REPLAY     │──► 200 (original response)
                                    │     └─ diff payload → 409        │
                                    │  2. load accounts (sorted)       │
                                    │  3. validate (funds, currency)   │──► 4xx + ROLLBACK (no trace)
                                    │  4. balanced txn (Σd ≡ Σc)       │
                                    │  5. write entries + balances     │
                                    │  6. append hash-chained audit    │
                                    │  7. store key + response         │
                                    │  COMMIT  ◄── all-or-nothing      │──► 201 (new transfer)
                                    └──────────────────────────────────┘
        crash before COMMIT ► nothing persisted ► retry re-executes    ═╗
        crash after  COMMIT ► all persisted     ► retry replays         ╠══ exactly-once
        duplicate request   ► replay of stored response                ═╝
```
