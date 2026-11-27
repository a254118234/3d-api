#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -d ".venv" ]; then
  source .venv/bin/activate
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}" --reload
