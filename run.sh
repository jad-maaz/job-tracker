#!/usr/bin/env bash
set -euo pipefail

# Always run from the project root directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR=".venv"

# Detect shell / OS environment (Git Bash/MSYS/Cygwin on Windows vs Linux/macOS/WSL)
UNAME_OUT="$(uname -s 2>/dev/null || echo unknown)"
case "$UNAME_OUT" in
    MINGW*|MSYS*|CYGWIN*)
        VENV_ACTIVATE="$VENV_DIR/Scripts/activate"
        VENV_PYTHON="$VENV_DIR/Scripts/python.exe"
        IS_WINDOWS_BASH=1
        ;;
    *)
        VENV_ACTIVATE="$VENV_DIR/bin/activate"
        VENV_PYTHON="$VENV_DIR/bin/python"
        IS_WINDOWS_BASH=0
        ;;
esac

find_system_python() {
    if [ "$IS_WINDOWS_BASH" -eq 1 ]; then
        if command -v python >/dev/null 2>&1; then
            echo "python"
            return 0
        elif command -v py >/dev/null 2>&1; then
            echo "py -3"
            return 0
        fi
    else
        if command -v python3 >/dev/null 2>&1; then
            echo "python3"
            return 0
        elif command -v python >/dev/null 2>&1; then
            echo "python"
            return 0
        fi
    fi
    return 1
}

# Create virtual environment if it doesn't exist yet
if [ ! -x "$VENV_PYTHON" ] || [ ! -f "$VENV_ACTIVATE" ]; then
    SYS_PYTHON="$(find_system_python)" || {
        echo "Error: Python 3 not found on PATH." >&2
        exit 1
    }
    echo "Creating virtual environment in $VENV_DIR..."
    # shellcheck disable=SC2086
    $SYS_PYTHON -m venv "$VENV_DIR"
fi

# Activate virtual environment
# shellcheck disable=SC1090
source "$VENV_ACTIVATE"

# Check if dependencies are installed inside the venv; install if missing
if ! "$VENV_PYTHON" -c "import streamlit, pandas" >/dev/null 2>&1; then
    echo "Installing dependencies from requirements.txt..."
    "$VENV_PYTHON" -m pip install -r requirements.txt
fi

# Launch Streamlit (opens browser automatically unless headless)
exec "$VENV_PYTHON" -m streamlit run app.py "$@"
