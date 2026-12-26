"""Environment-driven configuration. No secrets are hard-coded here."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _origins_env() -> list[str]:
    raw = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000",
    )
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


@dataclass(frozen=True)
class Settings:
    app_name: str = "Media Explorer Downloader API"
    version: str = "1.0.0"

    # Comma-separated list, e.g. CORS_ORIGINS=https://example.com,http://localhost:5173
    cors_origins: list[str] = field(default_factory=_origins_env)

    # Limits (worker must enforce the same values while downloading).
    max_duration_seconds: int = field(
        default_factory=lambda: _int_env("MAX_DURATION_SECONDS", 7200)
    )
    max_file_size_mb: int = field(
        default_factory=lambda: _int_env("MAX_FILE_SIZE_MB", 500)
    )

    # Basic per-IP rate limit for /api/* (health check excluded).
    rate_limit_requests: int = field(
        default_factory=lambda: _int_env("RATE_LIMIT_REQUESTS", 30)
    )
    rate_limit_window_seconds: int = field(
        default_factory=lambda: _int_env("RATE_LIMIT_WINDOW_SECONDS", 60)
    )

    # Where finished files live. Relative paths resolve against backend/.
    download_dir: Path = field(
        default_factory=lambda: _download_dir()
    )

    # Optional path to a Netscape-format cookies file owned by the operator.
    # Documented in API_CONTRACT.md. Cookies are never accepted via the API,
    # never extracted from a browser, and never used to bypass DRM/paywalls.
    ytdlp_cookies_file: str = field(
        default_factory=lambda: os.getenv("YTDLP_COOKIES_FILE", "").strip()
    )

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024


def _download_dir() -> Path:
    raw = os.getenv("DOWNLOAD_DIR", "downloads").strip() or "downloads"
    path = Path(raw)
    return path if path.is_absolute() else (BACKEND_DIR / path)


settings = Settings()
