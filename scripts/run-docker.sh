#!/usr/bin/env bash
# =============================================================================
# Media Explorer Downloader — run backend in Docker
# Usage:  ./scripts/run-docker.sh            # build + start (detached)
#         ./scripts/run-docker.sh logs       # follow API logs
#         ./scripts/run-docker.sh down       # stop and remove containers
#         ./scripts/run-docker.sh restart    # restart the API service
# Note:   downloads live in the named volume "its2pawan-downloader-downloads"
#         and survive `down` (only `docker compose down -v` deletes them).
# =============================================================================
set -euo pipefail

cd "$(dirname "$0")/.."

# --- Resolve compose command (v2 plugin preferred, v1 binary fallback) -------
if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE=(docker-compose)
else
  echo "ERROR: Docker Compose not found." >&2
  echo "Install Docker: https://docs.docker.com/get-docker/" >&2
  echo "Or run without Docker: ./scripts/run-local.sh" >&2
  exit 1
fi

# --- First run: create .env from the example so defaults are explicit --------
if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
  echo "Created .env from .env.example — edit it before going to production"
  echo "(especially CORS_ORIGINS: set your real frontend domain)."
fi

PORT="${PORT:-8000}"
# Respect PORT from .env for the printed URL, if set there.
if [ -f ".env" ]; then
  ENV_PORT="$(grep -E '^PORT=' .env | tail -n1 | cut -d= -f2- | tr -d '[:space:]' || true)"
  [ -n "${ENV_PORT:-}" ] && PORT="$ENV_PORT"
fi

case "${1:-up}" in
  up)
    "${COMPOSE[@]}" up --build -d
    echo
    echo "Backend starting:  http://localhost:${PORT}"
    echo "Health check:      http://localhost:${PORT}/api/health"
    echo "Logs:              ./scripts/run-docker.sh logs"
    echo "Stop:              ./scripts/run-docker.sh down"
    ;;
  logs)
    exec "${COMPOSE[@]}" logs -f api
    ;;
  down)
    "${COMPOSE[@]}" down
    echo "Stopped. Downloads volume kept (use 'docker compose down -v' to wipe it)."
    ;;
  restart)
    "${COMPOSE[@]}" restart api
    echo "API restarted: http://localhost:${PORT}"
    ;;
  *)
    echo "Usage: $0 [up|logs|down|restart]" >&2
    exit 1
    ;;
esac
