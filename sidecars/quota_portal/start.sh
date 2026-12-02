#!/bin/sh
set -eu

SIDECAR_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "$SIDECAR_DIR/../.." && pwd)

# Ensure common user tool paths are available when launched from the desktop app
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ -x "$REPO_ROOT/.venv/bin/python" ]; then
  exec "$REPO_ROOT/.venv/bin/python" "$SIDECAR_DIR/run_sidecar.py"
elif command -v uv >/dev/null 2>&1; then
  exec uv run --project "$REPO_ROOT" python "$SIDECAR_DIR/run_sidecar.py"
else
  exec python3 "$SIDECAR_DIR/run_sidecar.py"
fi
