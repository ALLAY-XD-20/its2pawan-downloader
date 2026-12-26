"""GET /api/lite/health — Vercel serverless (lite mode, no ffmpeg, no queue)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler


def health_payload() -> dict:
    # Do not import yt_dlp here: it is heavy and made the Lite health
    # check hang on cold starts ("Server check ho raha hai..." stuck).
    # Presence + version from package metadata is enough for health.
    try:
        from importlib import metadata, util

        available = util.find_spec("yt_dlp") is not None
        version = metadata.version("yt-dlp") if available else None
    except Exception:  # pragma: no cover - import guard
        version, available = None, False
    return {
        "status": "ok" if available else "degraded",
        "mode": "vercel-lite",
        "version": "1.0.0",
        "yt_dlp_available": available,
        "yt_dlp_version": version,
        "ffmpeg_available": False,
        "conversion_available": False,
        "worker_available": False,
        "jobs": 0,
        "proxy_rotation_enabled": (os.getenv("USE_PROXY_ROTATION") is None or os.getenv("USE_PROXY_ROTATION", "").strip().lower() in ("1", "true", "yes", "on")),
        "proxy_sources": 10,
        "proxy_auto_refresh_seconds": 900,
        "proxy_live_mode": "always-on background check, fastest first",
        "proxy_max_retries": max(0, min(5, int(os.getenv("PROXY_MAX_RETRIES", "3")))) if os.getenv("PROXY_MAX_RETRIES", "3").isdigit() else 3,
        "endpoints": ["GET /api/lite/health", "POST /api/lite/info", "GET /api/lite/download"],
        "note": (
            "Lite mode: info + direct-format redirect only. No merging, no MP3 "
            "conversion (audio is the source's native format), no job queue. "
            "On IP-block, Lite retries through always-live multi-source public proxy rotation (auto-refresh 15 min, background health check, fastest first)."
        ),
        "time": datetime.now(timezone.utc).isoformat(),
    }


class handler(BaseHTTPRequestHandler):
    def _send(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self) -> None:
        payload = health_payload()
        self._send(payload, 200 if payload["yt_dlp_available"] else 503)

    do_HEAD = do_GET

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")
        self.end_headers()

    def log_message(self, *args) -> None:  # keep function logs clean
        pass
