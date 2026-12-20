#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8000}"

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
pip install -q -r requirements.txt

echo "My View on Stocks -> http://localhost:${PORT}"
exec uvicorn backend.main:app --host 127.0.0.1 --port "${PORT}"
