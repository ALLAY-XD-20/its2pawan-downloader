"""API contract tests: health, info (mocked yt-dlp), jobs, domain/SSRF blocks.

Contract source: backend/API_CONTRACT.md
Run:  python -m pytest tests -q        (from the project root)
No network, no real downloads: yt-dlp is faked in conftest.py and the job
worker enqueue is patched to a recorder.
"""

from __future__ import annotations

import pytest

from conftest import FakeYoutubeDL, health_path

YOUTUBE_URL = "https://www.youtube.com/watch?v=mock123"
BLOCKED_STATUSES = {400, 403, 422}  # contract uses 422; tolerate 400/403


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------
def test_health_ok_and_shape(client, main_module):
    response = client.get(health_path(main_module))
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    # Contract fields (extra fields are allowed).
    for field in ("version", "yt_dlp_available", "worker_available", "jobs", "time"):
        assert field in body, f"health response missing {field!r}: {body}"
    assert isinstance(body["yt_dlp_available"], bool)
    assert isinstance(body["worker_available"], bool)
    assert isinstance(body["jobs"], int)


# ---------------------------------------------------------------------------
# POST /api/info with mocked yt-dlp
# ---------------------------------------------------------------------------
def test_info_returns_metadata_and_sanitised_formats(client):
    response = client.post("/api/info", json={"url": YOUTUBE_URL})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == "mock123"
    assert body["title"] == "Mock Video Title"
    assert body["uploader"] == "Mock Uploader"
    assert body["duration"] == 212
    assert body["thumbnail"].startswith("https://")

    formats = body["formats"]
    format_ids = [fmt["format_id"] for fmt in formats]
    assert "137" in format_ids and "140" in format_ids
    assert "sb0" not in format_ids, "storyboard formats must be filtered out"
    for fmt in formats:
        # Direct stream URLs must never be exposed to clients.
        assert "url" not in fmt, f"format leaked a stream URL: {fmt}"
    assert "googlevideo.com" not in response.text

    # yt-dlp was asked for metadata only, never a download.
    assert len(FakeYoutubeDL.calls) == 1
    assert FakeYoutubeDL.calls[0]["url"] == YOUTUBE_URL
    assert FakeYoutubeDL.calls[0]["download"] is False


def test_info_extractor_failure_is_422_not_500(client):
    FakeYoutubeDL.raise_error = True
    response = client.post("/api/info", json={"url": YOUTUBE_URL})
    assert response.status_code == 422, response.text
    assert "detail" in response.json()


def test_info_too_long_media_rejected(client):
    FakeYoutubeDL.duration = 10 * 60 * 60  # 10h, above the 2h default cap
    response = client.post("/api/info", json={"url": YOUTUBE_URL})
    assert response.status_code == 422, response.text


def test_info_missing_url_is_validation_error(client):
    assert client.post("/api/info", json={}).status_code == 422
    assert client.post("/api/info", json={"url": ""}).status_code in BLOCKED_STATUSES


# ---------------------------------------------------------------------------
# Jobs: create / status / list / file-not-ready / delete
# ---------------------------------------------------------------------------
def test_job_create_status_and_list(client, enqueued):
    created = client.post(
        "/api/jobs", json={"url": YOUTUBE_URL, "quality": "720p"}
    )
    assert created.status_code == 202, created.text
    job = created.json()
    assert job["id"]
    assert job["url"] == YOUTUBE_URL
    assert job["quality"] == "720p"
    assert job["status"] in {"queued", "downloading", "processing"}
    assert job["progress"] == 0.0
    assert job["download_url"] is None
    # Server-side filesystem path must never be exposed.
    assert "file_path" not in job
    # The (patched) worker was handed exactly this job; no real download ran.
    assert len(enqueued) == 1

    status = client.get(f"/api/jobs/{job['id']}")
    assert status.status_code == 200
    assert status.json()["id"] == job["id"]
    assert status.json()["status"] == job["status"]

    listing = client.get("/api/jobs")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] >= 1
    assert job["id"] in [item["id"] for item in body["jobs"]]


def test_job_create_defaults_and_audio_quality(client):
    default = client.post("/api/jobs", json={"url": YOUTUBE_URL})
    assert default.status_code == 202, default.text
    assert default.json()["quality"] == "best"

    # quality=audio is the MP3/audio-extraction path.
    audio = client.post(
        "/api/jobs", json={"url": YOUTUBE_URL, "quality": "audio"}
    )
    assert audio.status_code == 202, audio.text
    assert audio.json()["quality"] == "audio"


def test_job_create_format_id_passthrough(client):
    created = client.post(
        "/api/jobs",
        json={"url": YOUTUBE_URL, "quality": "best", "format_id": "137"},
    )
    assert created.status_code == 202, created.text
    assert created.json()["format_id"] == "137"


def test_job_create_invalid_quality_rejected(client):
    response = client.post(
        "/api/jobs", json={"url": YOUTUBE_URL, "quality": "8k-ultra"}
    )
    assert response.status_code == 422, response.text


def test_job_unknown_id_404(client):
    assert client.get("/api/jobs/does-not-exist").status_code == 404
    assert client.delete("/api/jobs/does-not-exist").status_code == 404


def test_job_file_not_ready_409(client):
    created = client.post("/api/jobs", json={"url": YOUTUBE_URL})
    job_id = created.json()["id"]
    response = client.get(f"/api/jobs/{job_id}/file")
    assert response.status_code == 409, response.text


def test_job_delete_then_gone(client):
    created = client.post("/api/jobs", json={"url": YOUTUBE_URL})
    job_id = created.json()["id"]
    assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


# ---------------------------------------------------------------------------
# Domain allowlist blocks (unsupported / lookalike hosts)
# ---------------------------------------------------------------------------
UNSUPPORTED_URLS = [
    "https://example.com/video/1",
    "https://evil-youtube.com/watch?v=mock123",
    "https://youtube.com.evil.com/watch?v=mock123",
    "https://notyoutube.com/watch?v=mock123",
    "https://vimeo.com.evil.io/12345",
    "https://sub.example.org/watch?v=mock123",
]


@pytest.mark.parametrize("url", UNSUPPORTED_URLS)
def test_unsupported_domain_blocked_on_info(client, url):
    response = client.post("/api/info", json={"url": url})
    assert response.status_code in BLOCKED_STATUSES, (url, response.text)
    assert FakeYoutubeDL.calls == [], "yt-dlp must not run for blocked domains"


@pytest.mark.parametrize("url", UNSUPPORTED_URLS)
def test_unsupported_domain_blocked_on_job_create(client, enqueued, url):
    response = client.post("/api/jobs", json={"url": url})
    assert response.status_code in BLOCKED_STATUSES, (url, response.text)
    assert enqueued == [], "blocked jobs must never reach the worker"


# ---------------------------------------------------------------------------
# SSRF blocks (localhost / private / metadata / credential / scheme tricks)
# ---------------------------------------------------------------------------
SSRF_URLS = [
    "http://localhost:8000/admin",
    "http://127.0.0.1/admin",
    "http://127.0.0.1:2375/version",
    "http://[::1]/admin",
    "http://10.0.0.5/internal",
    "http://172.16.0.9/internal",
    "http://192.168.1.1/router",
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata endpoint
    "http://metadata.google.internal/computeMetadata/v1/",
    "http://printer.local/status",
    "https://user:pass@www.youtube.com/watch?v=mock123",  # embedded credentials
    "https://www.youtube.com:8443/watch?v=mock123",  # non-standard port
    "file:///etc/passwd",
    "ftp://www.youtube.com/watch?v=mock123",
    "javascript:alert(1)",
    "//www.youtube.com/watch?v=mock123",  # scheme-relative, no scheme
]


@pytest.mark.parametrize("url", SSRF_URLS)
def test_ssrf_and_scheme_tricks_blocked(client, enqueued, url):
    info = client.post("/api/info", json={"url": url})
    assert info.status_code in BLOCKED_STATUSES, (url, info.text)
    job = client.post("/api/jobs", json={"url": url})
    assert job.status_code in BLOCKED_STATUSES, (url, job.text)
    assert FakeYoutubeDL.calls == [], "yt-dlp must not run for SSRF URLs"
    assert enqueued == [], "SSRF jobs must never reach the worker"
