#!/usr/bin/env bash
# Start the Ledger API locally. Run ./install.sh once first.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo "No .venv found - running ./install.sh first..."
    ./install.sh
fi

exec ./.venv/bin/python main.py
