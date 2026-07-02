"""FastAPI application factory with explicit dependency wiring.

`create_app` is the composition root: the ONE place where concrete
infrastructure (SQLite) is bound to abstract ports. Tests and the
correctness harness build the same object graph with different pieces
(in-memory DBs, armed fault injectors) - no monkey-patching needed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from ledger.api.errors import ledger_error_handler
from ledger.api.v1.routes import router as v1_router
from ledger.application.fault_injection import FaultInjector
from ledger.application.services import (
    AccountService,
    AuditService,
    LedgerService,
    ReconciliationService,
)
from ledger.domain.errors import LedgerError
from ledger.infrastructure.database import init_schema
from ledger.infrastructure.unit_of_work import SqliteUnitOfWorkFactory


@dataclass
class ServiceContainer:
    accounts: AccountService
    ledger: LedgerService
    reconciliation: ReconciliationService
    audit: AuditService


def build_services(db_path: str | Path, fault_injector: FaultInjector | None = None) -> ServiceContainer:
    init_schema(db_path)
    uow_factory = SqliteUnitOfWorkFactory(db_path)
    return ServiceContainer(
        accounts=AccountService(uow_factory),
        ledger=LedgerService(uow_factory, fault_injector),
        reconciliation=ReconciliationService(uow_factory),
        audit=AuditService(uow_factory),
    )


async def _http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        body = {"error": detail}
    else:
        body = {"error": {"code": "http_error", "message": str(detail)}}
    return JSONResponse(status_code=exc.status_code, content=body)


def create_app(db_path: str | Path = "ledger.db") -> FastAPI:
    app = FastAPI(
        title="Ledger - a provably-correct double-entry money-movement core",
        version="1.0.0",
        description=(
            "Every transaction balances (Σ debits ≡ Σ credits). Money-moving "
            "endpoints require an `Idempotency-Key` header and execute exactly "
            "once, even under crashes, retries, and duplicate webhooks. "
            "All history is recorded in an immutable, hash-chained audit log."
        ),
    )
    app.state.services = build_services(db_path)
    app.include_router(v1_router)
    app.add_exception_handler(LedgerError, ledger_error_handler)
    app.add_exception_handler(HTTPException, _http_exception_handler)

    @app.get("/health", tags=["meta"])
    def health() -> dict:
        return {"status": "ok"}

    return app
