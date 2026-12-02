#!/usr/bin/env bash
# Start Dochub for UAT on this Mac. Shares the same qmd binary as PRD;
# uses a separate data root and port. Override any variable before running.
# Uses the project .venv; creates it with Python 3.12+ if it is missing.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

VENV="${ROOT}/.venv"
PYTHON="${VENV}/bin/python"

require_python312() {
  local bin="$1"
  if ! "$bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
    echo "Dochub needs Python 3.12 or newer. Checked: $bin" >&2
    "$bin" --version >&2 || true
    exit 1
  fi
}

if [[ ! -x "$PYTHON" ]]; then
  SYSPY=""
  for candidate in python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      SYSPY="$(command -v "$candidate")"
      break
    fi
  done
  if [[ -z "$SYSPY" ]]; then
    echo "No Python 3 interpreter found. Install Python 3.12+ first." >&2
    exit 1
  fi
  require_python312 "$SYSPY"
  echo "Creating virtualenv at ${VENV} with ${SYSPY}"
  "$SYSPY" -m venv "$VENV"
fi

require_python312 "$PYTHON"

export DOCHUB_DATA_ROOT="${DOCHUB_DATA_ROOT:-$HOME/Documents/dochub}"
export DOCHUB_BIND="${DOCHUB_BIND:-0.0.0.0}"
export DOCHUB_PORT="${DOCHUB_PORT:-8787}"
export DOCHUB_PUBLIC_CURATORS="${DOCHUB_PUBLIC_CURATORS:-1}"
export PYTHONPATH="${ROOT}/src${PYTHONPATH:+:$PYTHONPATH}"

mkdir -p "$DOCHUB_DATA_ROOT"

if [[ -z "${DOCHUB_QMD_BIN:-}" ]] && ! command -v qmd >/dev/null 2>&1; then
  echo "qmd is not on PATH. Install it or set DOCHUB_QMD_BIN." >&2
  exit 1
fi

echo "Starting Dochub UAT on ${DOCHUB_BIND}:${DOCHUB_PORT}"
echo "Data root: ${DOCHUB_DATA_ROOT}"
echo "Public curators: ${DOCHUB_PUBLIC_CURATORS}"
echo "Python: ${PYTHON}"

exec "$PYTHON" -m dochub serve
