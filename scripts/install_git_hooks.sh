#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOOK_PATH="${REPO_ROOT}/.git/hooks/pre-commit"

cat << 'EOF' > "${HOOK_PATH}"
#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "${REPO_ROOT}"

echo "[pre-commit] Running 3D Digital Twin Architecture & Permission Boundary Gate..."
if [ -x "./.venv/bin/python" ]; then
  ./.venv/bin/python scripts/verify_boundaries.py
else
  python3 scripts/verify_boundaries.py
fi
EOF

chmod +x "${HOOK_PATH}"
echo "Installed Git pre-commit boundary hook -> ${HOOK_PATH}"
