#!/usr/bin/env bash
# One-shot local setup for Ledger. Run:  ./install.sh
# Creates an isolated virtualenv (.venv) and installs everything needed.
# No Docker, no external database, no config - SQLite is embedded.

set -euo pipefail
cd "$(dirname "$0")"

echo "==> Checking Python..."
PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "ERROR: python3 not found. Install Python 3.10+ first (https://www.python.org/downloads/)." >&2
    exit 1
fi
"$PYTHON" - <<'EOF'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"ERROR: Python 3.10+ required, found {sys.version.split()[0]}")
print(f"    Python {sys.version.split()[0]} OK")
EOF

echo "==> Creating virtualenv (.venv)..."
"$PYTHON" -m venv .venv

echo "==> Installing dependencies..."
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -r requirements.txt

echo
echo "Done. Setup took one command; here is everything you can run:"
echo
echo "  ./run.sh                                     # start the API -> http://127.0.0.1:8000/docs"
echo "  ./scripts/demo.sh                            # 2-minute guided tour (needs the API running)"
echo "  .venv/bin/python -m pytest tests/ -q         # full test suite"
echo "  .venv/bin/python -m harness.run              # correctness harness, 1k scenarios"
echo "  .venv/bin/python -m harness.run --scenarios 100000   # the full headline run"
