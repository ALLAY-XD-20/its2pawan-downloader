#!/usr/bin/env bash
# =============================================================================
# Media Explorer Downloader — run backend locally (no Docker)
# Usage:  ./scripts/run-local.sh
# Env:    PORT=8000 HOST=0.0.0.0 APP_MODULE=backend.app.main:app ./scripts/run-local.sh
# Needs:  python3 (3.10+), ffmpeg on PATH (yt-dlp merges audio+video with it)
# =============================================================================
set -euo pipefail

# Always run from the project root, wherever the script was called from.
cd "$(dirname "$0")/.."

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"
APP_MODULE="${APP_MODULE:-backend.app.main:app}"

# --- Pick a Python interpreter ------------------------------------------------
if command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON=python
else
  echo "ERROR: python3 not found. Install Python 3.10+ first." >&2
  exit 1
fi

# --- ffmpeg check (warn, don't block: some formats work without it, but
# --- merged/audio-extract downloads will fail) --------------------------------
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "WARNING: ffmpeg not found on PATH." >&2
  echo "  yt-dlp needs it to merge audio+video and extract audio." >&2
  echo "  Install:  sudo apt install ffmpeg   |   brew install ffmpeg" >&2
fi

# --- Virtualenv ---------------------------------------------------------------
if [ ! -d ".venv" ]; then
  echo "Creating virtualenv in .venv ..."
  "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# --- Dependencies -------------------------------------------------------------
if [ -f "requirements.txt" ]; then
  pip install --upgrade pip
  pip install -r requirements.txt
elif [ -f "backend/requirements.txt" ]; then
  pip install --upgrade pip
  pip install -r backend/requirements.txt
else
  echo "WARNING: no requirements.txt found; installing minimal deps." >&2
  pip install --upgrade pip
  pip install "fastapi" "uvicorn[standard]" "yt-dlp"
fi

# --- Load .env if present (simple KEY=VALUE lines) ----------------------------
if [ -f ".env" ]; then
  echo "Loading .env ..."
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
  HOST="${HOST:-0.0.0.0}"
  PORT="${PORT:-8000}"
  APP_MODULE="${APP_MODULE:-backend.app.main:app}"
fi

mkdir -p "${DOWNLOAD_DIR:-./downloads}"

echo "Starting backend: http://${HOST}:${PORT}  (module: ${APP_MODULE})"
echo "Frontend: open frontend/index.html or serve it, e.g."
echo "  python3 -m http.server 5500 --directory frontend"
exec uvicorn "$APP_MODULE" --host "$HOST" --port "$PORT" --reload
