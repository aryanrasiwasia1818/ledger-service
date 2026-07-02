"""Randomized crash/retry/concurrency simulator.

Each *scenario* is an independent miniature world, fully determined by
(seed, scenario_index):

  1. Create 2-6 accounts (mixed asset/liability) and fund the wallets.
  2. Run a random schedule of operations, where each operation may be:
       - a plain transfer,
       - a transfer that CRASHES at a random named crash point and is then
         retried with the same idempotency key (like a real client would),
       - a duplicate submission (same key re-sent 2-4 times, modelling
         webhook re-delivery / double-clicks),
       - a CONCURRENT burst: several threads firing transfers at once,
         including racing duplicates of the same key,
       - an intentionally invalid request (insufficient funds, unknown
         account) which must fail atomically - no partial writes.
  3. Run the full invariant suite (harness/invariants.py) on the survivor.

A failure prints the exact (seed, scenario) to reproduce it. Determinism
comes from seeding every RNG and never depending on wall-clock or thread
scheduling for scenario *generation* (only execution interleaving varies,
which is precisely the nondeterminism we want to stress).
"""

from __future__ import annotations

import random
import statistics
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from ledger.api.app import ServiceContainer, build_services
from ledger.application.dto import CreateAccountRequest, TransferRequest
from ledger.application.fault_injection import (
    CRASH_POINTS,
    DeterministicFaultInjector,
    SimulatedCrash,
)
from ledger.domain.errors import LedgerError
from harness.invariants import check_all


@dataclass
class SimulationStats:
    scenarios: int = 0
    operations: int = 0
    transfers_committed: int = 0
    crashes_injected: int = 0
    retries: int = 0
    duplicates_sent: int = 0
    concurrent_ops: int = 0
    rejected_invalid: int = 0
    invariant_violations: list[str] = field(default_factory=list)
    transfer_latencies_ms: list[float] = field(default_factory=list)

    def latency_percentile(self, pct: float) -> float:
        if not self.transfer_latencies_ms:
            return 0.0
        data = sorted(self.transfer_latencies_ms)
        idx = min(len(data) - 1, int(round(pct / 100.0 * len(data) + 0.5)) - 1)
        return data[max(idx, 0)]


class ScenarioRunner:
    def __init__(self, seed: int, scenario_index: int, stats: SimulationStats) -> None:
        self.rng = random.Random((seed, scenario_index))
        self.stats = stats
        self.scenario_index = scenario_index
        self.injector = DeterministicFaultInjector()
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = self.tmp.name
        self.services: ServiceContainer = build_services(self.db_path, self.injector)
        self.account_ids: list[str] = []

    # -- setup ---------------------------------------------------------------

    def setup_world(self) -> None:
        n_wallets = self.rng.randint(2, 5)
        cash_id = f"cash_{self.scenario_index}"
        self.services.accounts.create_account(
            CreateAccountRequest(cash_id, "Platform cash", "asset", "USD", allow_negative=False)
        )
        wallet_ids = []
        for i in range(n_wallets):
            wid = f"wallet_{self.scenario_index}_{i}"
            self.services.accounts.create_account(
                CreateAccountRequest(wid, f"Wallet {i}", "liability", "USD")
            )
            wallet_ids.append(wid)

        # Fund: debit cash / credit each wallet (both balances go up).
        for wid in wallet_ids:
            self._execute_transfer(
                TransferRequest(cash_id, wid, self.rng.randint(1_000, 100_000), "USD", "initial funding"),
                key=f"fund_{wid}",
            )
        self.account_ids = wallet_ids  # wallet<->wallet ops keep semantics obvious

    # -- operations ----------------------------------------------------------

    def run_operations(self) -> None:
        for _ in range(self.rng.randint(5, 15)):
            self.stats.operations += 1
            op = self.rng.choices(
                ["plain", "crash_retry", "duplicate", "concurrent", "invalid"],
                weights=[30, 25, 20, 15, 10],
            )[0]
            getattr(self, f"_op_{op}")()

    def _random_transfer_request(self) -> TransferRequest:
        src, dst = self.rng.sample(self.account_ids, 2)
        # wallet -> wallet: debit source wallet (balance down), credit dest.
        return TransferRequest(
            debit_account_id=src,
            credit_account_id=dst,
            amount=self.rng.randint(1, 5_000),
            currency="USD",
            description="simulated transfer",
        )

    def _execute_transfer(self, request: TransferRequest, key: str | None = None) -> None:
        key = key or f"key_{uuid.uuid4().hex}"
        t0 = time.perf_counter()
        try:
            self.services.ledger.transfer(request, idempotency_key=key)
            self.stats.transfers_committed += 1
            self.stats.transfer_latencies_ms.append((time.perf_counter() - t0) * 1000)
        except LedgerError:
            self.stats.rejected_invalid += 1

    def _op_plain(self) -> None:
        self._execute_transfer(self._random_transfer_request())

    def _op_crash_retry(self) -> None:
        """Arm a crash at a random point; retry with the SAME key until done."""
        request = self._random_transfer_request()
        key = f"key_{uuid.uuid4().hex}"
        self.injector.arm(self.rng.choice(CRASH_POINTS))
        try:
            for _attempt in range(3):  # crash injector disarms after one shot
                try:
                    self.services.ledger.transfer(request, idempotency_key=key)
                    self.stats.transfers_committed += 1
                    break
                except SimulatedCrash:
                    self.stats.crashes_injected += 1
                    self.stats.retries += 1
                except LedgerError:
                    # Rejected (e.g. insufficient funds) possibly BEFORE the
                    # armed point was reached - a legal outcome.
                    self.stats.rejected_invalid += 1
                    break
        finally:
            self.injector.disarm()  # never leak an armed crash into later ops

    def _op_duplicate(self) -> None:
        """Same key, same payload, sent 2-4 times: must apply exactly once."""
        request = self._random_transfer_request()
        key = f"key_{uuid.uuid4().hex}"
        for i in range(self.rng.randint(2, 4)):
            self.stats.duplicates_sent += 1 if i else 0
            self._execute_transfer(request, key=key)
            self.stats.transfers_committed -= 1 if i else 0  # replays aren't new commits

    def _op_concurrent(self) -> None:
        """Threads race: independent transfers plus duplicate-key races."""
        threads: list[threading.Thread] = []
        shared_request = self._random_transfer_request()
        shared_key = f"key_{uuid.uuid4().hex}"

        def submit_shared() -> None:
            try:
                self.services.ledger.transfer(shared_request, idempotency_key=shared_key)
            except LedgerError:
                pass

        def submit_random() -> None:
            request = None
            with self._rng_lock:
                request = self._random_transfer_request()
                key = f"key_{uuid.uuid4().hex}"
            try:
                self.services.ledger.transfer(request, idempotency_key=key)
            except LedgerError:
                pass

        for _ in range(2):
            threads.append(threading.Thread(target=submit_shared))
        for _ in range(self.rng.randint(1, 3)):
            threads.append(threading.Thread(target=submit_random))
        self.rng.shuffle(threads)
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.stats.concurrent_ops += len(threads)

    _rng_lock = threading.Lock()

    def _op_invalid(self) -> None:
        """Requests that MUST be rejected with zero side effects."""
        kind = self.rng.choice(["overdraft", "unknown_account", "bad_currency"])
        if kind == "overdraft":
            request = self._random_transfer_request()
            request = TransferRequest(
                request.debit_account_id, request.credit_account_id,
                10_000_000_000, "USD", "overdraft attempt",
            )
        elif kind == "unknown_account":
            request = TransferRequest("no_such_account", self.rng.choice(self.account_ids), 100, "USD")
        else:
            src, dst = self.rng.sample(self.account_ids, 2)
            request = TransferRequest(src, dst, 100, "EUR", "wrong currency")
        self._execute_transfer(request)

    # -- verdict ---------------------------------------------------------------

    def check_invariants(self) -> list[str]:
        report = check_all(self.services, self.db_path)
        return [
            f"[seed-scenario {self.scenario_index}] {v}" for v in report.violations
        ]

    def cleanup(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            Path(self.db_path + suffix).unlink(missing_ok=True)


def _run_chunk(args: tuple[int, int, int]) -> SimulationStats:
    """Worker entry point: run scenarios [start, start+count) for a seed."""
    seed, start, count = args
    stats = SimulationStats()
    for i in range(start, start + count):
        runner = ScenarioRunner(seed, i, stats)
        try:
            runner.setup_world()
            runner.run_operations()
            stats.invariant_violations.extend(runner.check_invariants())
        finally:
            runner.cleanup()
        stats.scenarios += 1
    return stats


def merge_stats(parts: list[SimulationStats]) -> SimulationStats:
    total = SimulationStats()
    for p in parts:
        total.scenarios += p.scenarios
        total.operations += p.operations
        total.transfers_committed += p.transfers_committed
        total.crashes_injected += p.crashes_injected
        total.retries += p.retries
        total.duplicates_sent += p.duplicates_sent
        total.concurrent_ops += p.concurrent_ops
        total.rejected_invalid += p.rejected_invalid
        total.invariant_violations.extend(p.invariant_violations)
        total.transfer_latencies_ms.extend(p.transfer_latencies_ms)
    return total


def run_simulation_parallel(scenarios: int, seed: int, workers: int) -> SimulationStats:
    """Scenarios are fully independent worlds -> embarrassingly parallel.

    Determinism is preserved: scenario i behaves identically no matter
    which worker executes it, because its RNG is seeded with (seed, i).
    """
    from concurrent.futures import ProcessPoolExecutor, as_completed

    chunk = max(25, scenarios // (workers * 8) or 1)
    tasks = []
    start = 0
    while start < scenarios:
        count = min(chunk, scenarios - start)
        tasks.append((seed, start, count))
        start += count

    parts: list[SimulationStats] = []
    done_scenarios = 0
    t0 = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_chunk, t) for t in tasks]
        for future in as_completed(futures):
            part = future.result()
            parts.append(part)
            done_scenarios += part.scenarios
            elapsed = time.perf_counter() - t0
            print(
                f"  {done_scenarios}/{scenarios} scenarios | "
                f"{sum(len(p.invariant_violations) for p in parts)} violations | "
                f"{done_scenarios / elapsed:.0f} scen/s",
                flush=True,
            )
    return merge_stats(parts)


def run_simulation(scenarios: int, seed: int, progress_every: int = 500) -> SimulationStats:
    stats = SimulationStats()
    t_start = time.perf_counter()
    for i in range(scenarios):
        runner = ScenarioRunner(seed, i, stats)
        try:
            runner.setup_world()
            runner.run_operations()
            stats.invariant_violations.extend(runner.check_invariants())
        finally:
            runner.cleanup()
        stats.scenarios += 1
        if progress_every and (i + 1) % progress_every == 0:
            elapsed = time.perf_counter() - t_start
            rate = (i + 1) / elapsed
            print(
                f"  {i + 1}/{scenarios} scenarios | {stats.operations} ops | "
                f"{stats.crashes_injected} crashes | "
                f"{len(stats.invariant_violations)} violations | {rate:.0f} scen/s",
                flush=True,
            )
    return stats


def print_report(stats: SimulationStats, seed: int, elapsed_s: float) -> None:
    p50 = stats.latency_percentile(50)
    p99 = stats.latency_percentile(99)
    print()
    print("=" * 68)
    print("  CORRECTNESS HARNESS REPORT")
    print("=" * 68)
    print(f"  seed                          {seed}")
    print(f"  scenarios                     {stats.scenarios:,}")
    print(f"  operations                    {stats.operations:,}")
    print(f"  transfers committed           {stats.transfers_committed:,}")
    print(f"  crashes injected              {stats.crashes_injected:,}")
    print(f"  crash retries                 {stats.retries:,}")
    print(f"  duplicate submissions         {stats.duplicates_sent:,}")
    print(f"  concurrent operations         {stats.concurrent_ops:,}")
    print(f"  invalid requests rejected     {stats.rejected_invalid:,}")
    print(f"  transfer latency p50 / p99    {p50:.2f} ms / {p99:.2f} ms")
    print(f"  wall time                     {elapsed_s:.1f} s")
    print("-" * 68)
    if stats.invariant_violations:
        print(f"  INVARIANT VIOLATIONS: {len(stats.invariant_violations)}")
        for v in stats.invariant_violations[:20]:
            print(f"    - {v}")
    else:
        print("  INVARIANT VIOLATIONS: 0")
        print("  Σ debits ≡ Σ credits held in every scenario.")
        print("  Exactly-once held under every crash, retry, and duplicate.")
        print("  Audit chain verified and replayed to identical balances.")
    print("=" * 68)
