"""Deterministic fault injection.

Services call ``fault_injector.check("<crash-point-name>")`` at every
critical step. In production the injector is a no-op. In the correctness
harness it is armed - either at explicit points or randomly via a seeded
RNG - and raises ``SimulatedCrash``, modelling a process dying mid-flight.

Because the crash points are *named and fixed*, every failure the simulator
finds is reproducible from (seed, scenario number) alone.
"""

from __future__ import annotations

import random
import threading
from typing import Optional


class SimulatedCrash(BaseException):
    """Inherits BaseException so ordinary `except Exception` blocks cannot
    accidentally swallow a simulated crash - just like a real SIGKILL."""

    def __init__(self, point: str) -> None:
        super().__init__(f"simulated crash at '{point}'")
        self.point = point


#: Every named crash point in the transfer path, in execution order.
CRASH_POINTS: tuple[str, ...] = (
    "before_idempotency_check",
    "after_idempotency_check",
    "after_balance_read",
    "after_balance_write",
    "after_transaction_insert",
    "after_audit_append",
    "before_commit",
    "after_commit",  # crash AFTER durability: retry must replay, not re-execute
)


class FaultInjector:
    """Base injector: never crashes. Inject this in production."""

    def check(self, point: str) -> None:  # noqa: ARG002
        return


class DeterministicFaultInjector(FaultInjector):
    """Crashes exactly once at a chosen point, then disarms.

    'Crash once, then let the retry succeed' models the real recovery story:
    a client with an idempotency key retries until it gets an answer.
    """

    def __init__(self, crash_at: Optional[str] = None) -> None:
        if crash_at is not None and crash_at not in CRASH_POINTS:
            raise ValueError(f"Unknown crash point {crash_at!r}. Valid: {CRASH_POINTS}")
        self._crash_at = crash_at
        self._lock = threading.Lock()

    def arm(self, point: str) -> None:
        if point not in CRASH_POINTS:
            raise ValueError(f"Unknown crash point {point!r}")
        with self._lock:
            self._crash_at = point

    def disarm(self) -> None:
        with self._lock:
            self._crash_at = None

    def check(self, point: str) -> None:
        with self._lock:
            if point == self._crash_at:
                self._crash_at = None  # disarm: the retry runs crash-free
                raise SimulatedCrash(point)


class RandomFaultInjector(FaultInjector):
    """Crashes at a random point with probability p, driven by a seeded RNG.

    Same seed => same crashes => fully reproducible chaos.
    """

    def __init__(self, seed: int, crash_probability: float = 0.3) -> None:
        self._rng = random.Random(seed)
        self._p = crash_probability
        self._lock = threading.Lock()

    def check(self, point: str) -> None:
        with self._lock:
            if self._rng.random() < self._p:
                raise SimulatedCrash(point)
