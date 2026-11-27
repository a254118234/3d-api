#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ -d ".venv" ]; then
  source .venv/bin/activate
fi

PRIMARY_PORT="${PORT:-8080}"
MIRROR_PID=""

cleanup() {
  if [ -n "${MIRROR_PID}" ] && kill -0 "${MIRROR_PID}" 2>/dev/null; then
    kill "${MIRROR_PID}" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

# When PORT is not forced to 8090 and 127.0.0.1:8090 is currently free (no external ThingsBoard guard-server running),
# also mirror 3d-api on 8090 (with DISABLE_SIMULATOR=1) so 3d-ngx Vite proxy (/api -> 127.0.0.1:8090) works out of the box.
if [ "${PRIMARY_PORT}" != "8090" ]; then
  if python3 -c "import socket, sys; s=socket.socket(); s.settimeout(0.2); busy=(s.connect_ex(('127.0.0.1', 8090))==0); s.close(); sys.exit(0 if not busy else 1)"; then
    DISABLE_SIMULATOR=1 uvicorn app.main:app --host 0.0.0.0 --port 8090 --reload &
    MIRROR_PID=$!
  fi
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PRIMARY_PORT}" --reload
