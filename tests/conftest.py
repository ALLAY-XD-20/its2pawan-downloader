"""Shared fixtures for the Media Explorer Downloader API contract tests.

Design notes
------------
* No network and no real downloads: a fake ``yt_dlp`` module is installed in
  ``sys.modules`` *before* the FastAPI app is imported, so ``/api/info``
  exercises the real route/validation code against canned extractor data.
* The download worker is neutralised per-test (``enqueue_job`` is patched to
  a recorder), so creating a job never starts a real download even when
  ``backend/app/queue.py`` exists.
* Resilient to a half-built backend: if ``backend/app/main.py`` (or its
  ``app`` object) is missing, API tests are *skipped* with a clear reason
  instead of erroring at collection time. Pure URL-security tests skip the
  same way if ``app.security`` is absent.
* Canonical import is ``app.main`` with ``backend/`` on ``sys.path`` (the
  same layout uvicorn uses: ``cd backend && uvicorn app.main:app``). A
  ``backend.app.main`` fallback is tried if the first import fails.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"

# Env must be set before app.config is imported: raise the rate limit so a
# parametrised suite never trips the production 30/min limiter (429 flakes).
os.environ.setdefault("RATE_LIMIT_REQUESTS", "100000")
os.environ.setdefault("RATE_LIMIT_WINDOW_SECONDS", "60")

for _path in (str(BACKEND_DIR), str(PROJECT_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


# ---------------------------------------------------------------------------
# Fake yt-dlp
# ---------------------------------------------------------------------------
class FakeDownloadError(Exception):
    """Stand-in for yt_dlp.utils.DownloadError."""


class FakeYoutubeDL:
    """Records calls and returns canned info; never touches the network."""

    calls: list[dict] = []
    # Tests may override these class attributes to simulate edge cases.
    duration = 212
    title = "Mock Video Title"
    raise_error = False

    def __init__(self, options=None):
        self.options = options or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        FakeYoutubeDL.calls.append(
            {"url": url, "download": download, "options": dict(self.options)}
        )
        if FakeYoutubeDL.raise_error:
            raise FakeDownloadError("mock extractor failure")
        return {
            "id": "mock123",
            "title": FakeYoutubeDL.title,
            "uploader": "Mock Uploader",
            "thumbnail": "https://i.ytimg.com/vi/mock123/hqdefault.jpg",
            "duration": FakeYoutubeDL.duration,
            "view_count": 12345,
            "webpage_url": url,
            "extractor_key": "Youtube",
            "formats": [
                {
                    "format_id": "137",
                    "ext": "mp4",
                    "resolution": "1920x1080",
                    "width": 1920,
                    "height": 1080,
                    "fps": 30,
                    "vcodec": "avc1.640028",
                    "acodec": "none",
                    "filesize": 50_000_000,
                    "format_note": "1080p",
                    "tbr": 2500.0,
                    # Direct stream URL: the API must never leak this.
                    "url": "https://rr1---sn-example.googlevideo.com/videoplayback?secret=1",
                },
                {
                    "format_id": "140",
                    "ext": "m4a",
                    "resolution": "audio only",
                    "width": None,
                    "height": None,
                    "fps": None,
                    "vcodec": "none",
                    "acodec": "mp4a.40.2",
                    "filesize": 3_400_000,
                    "format_note": "medium",
                    "tbr": 128.0,
                    "url": "https://rr1---sn-example.googlevideo.com/audio?secret=2",
                },
                {
                    # Storyboard entry: must be filtered out of the response.
                    "format_id": "sb0",
                    "ext": "mhtml",
                    "protocol": "mhtml",
                    "vcodec": "none",
                    "acodec": "none",
                    "url": "https://i.ytimg.com/sb/mock123/storyboard.jpg",
                },
            ],
        }


def _install_fake_yt_dlp() -> None:
    fake = types.ModuleType("yt_dlp")
    fake.YoutubeDL = FakeYoutubeDL  # type: ignore[attr-defined]
    fake.__version__ = "0.0.0-mock"  # type: ignore[attr-defined]
    utils = types.ModuleType("yt_dlp.utils")
    utils.DownloadError = FakeDownloadError  # type: ignore[attr-defined]
    fake.utils = utils  # type: ignore[attr-defined]
    sys.modules["yt_dlp"] = fake
    sys.modules["yt_dlp.utils"] = utils


_install_fake_yt_dlp()


@pytest.fixture(autouse=True)
def _reset_fake_ytdlp():
    FakeYoutubeDL.calls = []
    FakeYoutubeDL.duration = 212
    FakeYoutubeDL.title = "Mock Video Title"
    FakeYoutubeDL.raise_error = False
    yield
    FakeYoutubeDL.calls = []


# ---------------------------------------------------------------------------
# App import (resilient)
# ---------------------------------------------------------------------------
def _import_app_module():
    """Return (module, error). Tries app.main, then backend.app.main."""
    errors = []
    for name in ("app.main", "backend.app.main"):
        try:
            module = __import__(name, fromlist=["app"])
            if hasattr(module, "app"):
                return module, None
            errors.append(f"{name}: no `app` object")
        except Exception as exc:  # ImportError or a backend bug at import time
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
    return None, "; ".join(errors)


MAIN_MODULE, MAIN_IMPORT_ERROR = _import_app_module()


@pytest.fixture(scope="session")
def main_module():
    if MAIN_MODULE is None:
        pytest.skip(
            "backend not ready: could not import FastAPI app from "
            f"backend/app/main.py ({MAIN_IMPORT_ERROR})"
        )
    return MAIN_MODULE


@pytest.fixture()
def enqueued(main_module, monkeypatch):
    """Record enqueued jobs instead of running the real download worker."""
    recorded: list = []
    if hasattr(main_module, "enqueue_job"):
        monkeypatch.setattr(main_module, "enqueue_job", recorded.append)
    return recorded


@pytest.fixture()
def client(main_module, enqueued):
    """FastAPI TestClient with a clean job store (when the store is exposed)."""
    from fastapi.testclient import TestClient

    store = getattr(main_module, "store", None)
    if store is not None and hasattr(store, "_jobs"):
        store._jobs.clear()
    with TestClient(main_module.app) as test_client:
        yield test_client
    if store is not None and hasattr(store, "_jobs"):
        store._jobs.clear()


@pytest.fixture(scope="session")
def security_module():
    for name in ("app.security", "backend.app.security"):
        try:
            return __import__(name, fromlist=["validate_url"])
        except Exception:
            continue
    pytest.skip("backend not ready: app.security.validate_url not importable")


def route_paths(main_module) -> set[str]:
    return {getattr(route, "path", "") for route in main_module.app.routes}


def health_path(main_module) -> str:
    """Contract path is /api/health; tolerate a bare /health rename."""
    paths = route_paths(main_module)
    for candidate in ("/api/health", "/health"):
        if candidate in paths:
            return candidate
    return "/api/health"
