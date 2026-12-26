# =============================================================================
# Media Explorer Downloader — backend (FastAPI + yt-dlp + ffmpeg)
# =============================================================================
# DEPLOY TRUTH (read before deploying):
#   * yt-dlp is NOT reliable on Vercel serverless: functions have short
#     execution limits, a read-only/ephemeral filesystem (only /tmp, wiped
#     between invocations), no persistent downloads volume, and ffmpeg is
#     not available out of the box. Long downloads/merges will time out.
#   * Correct split:  frontend (static) -> Vercel
#                     backend (this image) -> VPS / Render / Railway / Fly.io
#     Then point the frontend at the backend via frontend/config.js
#     (API_BASE_URL) or the /api rewrite in vercel.json.
# =============================================================================

FROM python:3.12-slim

# --- System deps: ffmpeg is required by yt-dlp for merging audio+video
# --- and for audio extraction/conversion. ca-certificates for HTTPS sources.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    DOWNLOAD_DIR=/app/downloads \
    APP_MODULE=backend.app.main:app

WORKDIR /app

# Copy the whole project first so the install step below works whether
# requirements live at ./requirements.txt or ./backend/requirements.txt.
# (.dockerignore keeps downloads/, .env, venvs etc. out of the image.)
COPY . .

# Install Python deps from whichever requirements file exists.
# yt-dlp + uvicorn are installed explicitly as a safety net so the image
# still boots if a requirements file is missing/incomplete — pin versions
# in requirements.txt for reproducible builds.
RUN if [ -f requirements.txt ]; then \
        pip install --no-cache-dir -r requirements.txt; \
    elif [ -f backend/requirements.txt ]; then \
        pip install --no-cache-dir -r backend/requirements.txt; \
    else \
        echo "WARNING: no requirements.txt found, installing minimal deps"; \
    fi \
    && pip install --no-cache-dir "yt-dlp" "uvicorn[standard]" "fastapi"

# --- Non-root user. Downloads dir must be writable by it; when using the
# --- named volume in docker-compose.yml the volume inherits this ownership
# --- on first creation.
RUN groupadd --system appuser \
    && useradd --system --gid appuser --home-dir /app appuser \
    && mkdir -p /app/downloads \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

# Healthcheck hits the real health route /api/health first, then falls
# back to /health and / in case the route is renamed later.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, sys, urllib.request\np = os.environ.get('PORT', '8000')\nfor r in ('/api/health', '/health', '/'):\n    try:\n        urllib.request.urlopen(f'http://127.0.0.1:{p}' + r, timeout=4)\n        sys.exit(0)\n    except Exception:\n        pass\nsys.exit(1)"]

# APP_MODULE is overridable at runtime if the backend entrypoint moves;
# current entrypoint is backend/app/main.py exposing `app`.
CMD ["sh", "-c", "exec uvicorn ${APP_MODULE:-backend.app.main:app} --host ${HOST:-0.0.0.0} --port ${PORT:-8000}"]
