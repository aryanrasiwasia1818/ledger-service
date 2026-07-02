"""The invariant checker: the referee of every harness scenario.

After ANY sequence of operations - including crashed, retried, duplicated,
and concurrent ones - all of these must hold. A single violation fails the
scenario and is reported with the (seed, scenario) needed to reproduce it.

  I1  Trial balance:   Σ debit entries == Σ credit entries (per currency)
  I2  Balance honesty: every stored balance == balance derived from entries
  I3  Audit integrity: hash chain verifies from genesis
  I4  Replayability:   replaying the audit log reproduces every balance
  I5  Exactly-once:    every idempotency key maps to at most ONE transaction
  I6  No overdrafts:   no floor-protected account is negative
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ledger.api.app import ServiceContainer
from ledger.infrastructure.database import connect


@dataclass
class InvariantReport:
    violations: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations


def check_all(services: ServiceContainer, db_path: str) -> InvariantReport:
    report = InvariantReport()

    # I1 + I2 - reconciliation service recomputes everything from entries.
    recon = services.reconciliation.reconcile()
    if recon.trial_balance_debits != recon.trial_balance_credits:
        report.violations.append(
            f"I1 trial balance broken: debits={recon.trial_balance_debits} "
            f"credits={recon.trial_balance_credits}"
        )
    for mismatch in recon.mismatches:
        report.violations.append(f"I2 balance mismatch: {mismatch}")

    # I3 + I4 - audit chain + full reconstruction.
    audit = services.audit.verify()
    if not audit.chain_valid:
        report.violations.append(f"I3 audit chain broken at seq={audit.first_broken_seq}")
    if not audit.reconstruction_matches:
        report.violations.append("I4 audit replay does not reproduce live balances")

    # I5 + I6 - direct SQL checks (independent of the application code,
    # so a service-layer bug cannot hide itself).
    conn = connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT json_extract(payload, '$.idempotency_key') AS k, COUNT(*) AS n
                FROM audit_log WHERE event_type = 'transaction_posted'
                GROUP BY k HAVING n > 1
            )
            """
        ).fetchone()
        if row[0] > 0:
            report.violations.append(f"I5 exactly-once broken: {row[0]} keys with >1 transaction")

        negative = conn.execute(
            "SELECT id, balance FROM accounts WHERE allow_negative = 0 AND balance < 0"
        ).fetchall()
        for acc in negative:
            report.violations.append(f"I6 overdraft: account {acc['id']} balance={acc['balance']}")
    finally:
        conn.close()

    return report
