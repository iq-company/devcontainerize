#!/bin/bash
# Install the standalone ops CLI into the active virtual environment.
#
# Installs Python dependencies (click, pyyaml) and creates a wrapper script
# in the venv's bin/ directory so that `ops` is available on PATH.
#
# Usage:
#   source .venv/bin/activate
#   bash ops/scripts/install_ops.sh          # base deps only
#   bash ops/scripts/install_ops.sh --build  # include baker-cli for image builds
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPS_PY="$SCRIPT_DIR/ops.py"

if [ ! -f "$OPS_PY" ]; then
    echo "Error: ops.py not found at $OPS_PY" >&2
    exit 1
fi

if [ -z "${VIRTUAL_ENV:-}" ]; then
    echo "Error: No active virtual environment. Run 'source .venv/bin/activate' first." >&2
    exit 1
fi

VENV_BIN="$VIRTUAL_ENV/bin"

# Install Python dependencies. The exact baker-cli pin matters twice: versions
# before 1.2.0 ignore env_files silently, and ONE fixed version across all
# venvs keeps image checksums reproducible. The devcontainer preflight re-runs
# this on every start, so bumping the pin here upgrades every venv automatically.
DEPS="click pyyaml ruamel.yaml"
if [[ "${1:-}" == "--build" ]]; then
    DEPS="$DEPS baker-cli==1.2.0"
fi
echo "📦 Installing dependencies: $DEPS"
pip install --quiet $DEPS

# Create wrapper script
WRAPPER="$VENV_BIN/ops"
cat > "$WRAPPER" << WRAPPER_EOF
#!/bin/bash
exec "$VENV_BIN/python" "$OPS_PY" "\$@"
WRAPPER_EOF
chmod +x "$WRAPPER"

echo "✅ ops CLI installed → $(which ops)"
echo "   Run 'ops --help' to get started."

# direnv integration: auto-activate venv on cd
APP_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
if command -v direnv &>/dev/null; then
    if [ -f "$APP_ROOT/.envrc" ]; then
        direnv allow "$APP_ROOT" 2>/dev/null || true
        echo "✅ direnv: .envrc allowed — venv activates automatically on cd"
    fi
else
    echo "💡 Tip: Install direnv to auto-activate the venv when entering this directory."
    echo "   https://direnv.net"
fi
