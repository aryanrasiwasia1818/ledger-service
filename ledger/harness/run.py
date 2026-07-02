"""CLI for the correctness harness.

    python -m harness.run                      # 1,000 scenarios (quick)
    python -m harness.run --scenarios 100000   # the full headline run
    python -m harness.run --seed 1337          # reproduce a specific run

Exit code is non-zero on any invariant violation, so this slots straight
into CI as a merge gate.
"""

from __future__ import annotations

import argparse
import sys
import time

import os

from harness.simulator import print_report, run_simulation, run_simulation_parallel


def main() -> int:
    parser = argparse.ArgumentParser(description="Ledger correctness harness")
    parser.add_argument("--scenarios", type=int, default=1_000,
                        help="number of randomized scenarios (default 1000; headline run 100000)")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for full reproducibility")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1,
                        help="parallel worker processes (default: all cores)")
    args = parser.parse_args()

    print(
        f"Running {args.scenarios:,} randomized crash/retry/concurrency scenarios "
        f"(seed={args.seed}, workers={args.workers})..."
    )
    t0 = time.perf_counter()
    if args.workers > 1:
        stats = run_simulation_parallel(args.scenarios, args.seed, args.workers)
    else:
        stats = run_simulation(args.scenarios, args.seed)
    print_report(stats, args.seed, time.perf_counter() - t0)
    return 1 if stats.invariant_violations else 0


if __name__ == "__main__":
    sys.exit(main())
