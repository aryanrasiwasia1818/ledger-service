"""Entry point: `python main.py` (or `./scripts/run.sh`).

Config via environment:
    LEDGER_DB    path to the SQLite file (default ./ledger.db)
    LEDGER_PORT  port to serve on       (default 8000)
"""

from __future__ import annotations

import os

import uvicorn

from ledger.api.app import create_app

app = create_app(db_path=os.environ.get("LEDGER_DB", "ledger.db"))

if __name__ == "__main__":
    port = int(os.environ.get("LEDGER_PORT", "8000"))
    print(f"Ledger API -> http://127.0.0.1:{port}  (interactive docs at /docs)")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
