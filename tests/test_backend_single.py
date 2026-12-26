"""Tests for the single-file VPS backend (backend.py at project root).

yt-dlp is mocked at backend._extract_once / backend._download_once, so no
network and no real downloads. Run:
    pip install -r requirements-backend.txt -r tests/requirements-test.txt
    python -m pytest tests/test_backend_single.py -q
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import backend  # noqa: E402

YT_URL = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"

FAKE_INFO = {
    "id": "aqz-KE-bpKQ",
    "title": "Big Buck Bunny",
    "uploader": "Blender",
    "thumbnail": "https://i.ytimg.com/vi/aqz-KE-bpKQ/hqdefault.jpg",
    "duration": 596,
    "webpage_url": YT_URL,
    "extractor_key": "Youtube",
    "formats": [
        {"format_id": "18", "ext": "mp4", "width": 640, "height": 360,
         "vcodec": "avc1", "acodec": "mp4a", "url": "https://example.invalid/v",
         "protocol": "https"},
        {"format_id": "140", "ext": "m4a", "vcodec": "none",
         "acodec": "mp4a", "abr": 128, "url": "https://example.invalid/a",
         "protocol": "https"},
    ],
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(backend.settings, "download_dir", tmp_path)
    monkeypatch.setattr(backend.settings, "backend_api_key", "")
    backend._rate_limiter.reset()
    backend.store._jobs.clear()
    with TestClient(backend.app) as test_client:
        yield test_client
    backend.store._jobs.clear()


def test_health_worker_available(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["mode"] == "vps-full"
    assert data["worker_available"] is True


def test_docs_open(client):
    response = client.get("/api/docs")
    assert response.status_code == 200
    assert "swagger" in response.text.lower()


def test_info_mocked(client, monkeypatch):
    monkeypatch.setattr(backend, "_extract_once",
                        lambda url, client=None: dict(FAKE_INFO))
    response = client.post("/api/info", json={"url": YT_URL})
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Big Buck Bunny"
    assert data["platform"] == "YouTube"
    assert data["available_heights"] == [360]
    # Direct stream URLs must never be exposed.
    assert all("url" not in fmt for fmt in data["formats"])


def test_info_rejects_unsupported_and_private(client):
    bad = client.post("/api/info", json={"url": "https://example.com/video"})
    assert bad.status_code == 422
    private = client.post("/api/info", json={"url": "http://127.0.0.1:8000/x"})
    assert private.status_code in (400, 422)


def test_job_flow_mocked(client, monkeypatch, tmp_path):
    def fake_download(job, client=None, proxy=None):
        out_dir = backend._job_dir(job.id)
        out_dir.mkdir(parents=True, exist_ok=True)
        final = out_dir / "Big Buck Bunny.mp4"
        final.write_bytes(b"fake-video-bytes")
        job.title = "Big Buck Bunny"
        return {"file_path": str(final), "file_name": final.name,
                "file_size": final.stat().st_size, "ext": "mp4",
                "title": job.title}

    monkeypatch.setattr(backend, "_download_once", fake_download)
    created = client.post("/api/jobs",
                          json={"url": YT_URL, "quality": "720",
                                "format": "mp4"})
    assert created.status_code == 202
    job_id = created.json()["id"]

    deadline = time.time() + 10
    job = {}
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert job["status"] == "done", job
    assert job["progress"] == 100.0
    assert job["download_url"] == f"/api/jobs/{job_id}/file"

    listing = client.get("/api/jobs").json()
    assert listing["total"] >= 1

    file_response = client.get(f"/api/jobs/{job_id}/file")
    assert file_response.status_code == 200
    assert file_response.content == b"fake-video-bytes"

    assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


def test_api_key_enforced_when_set(client, monkeypatch):
    monkeypatch.setattr(backend.settings, "backend_api_key", "test-secret")
    assert client.get("/api/health").status_code == 200  # health is public
    assert client.get("/api/jobs").status_code == 401
    ok = client.get("/api/jobs", headers={"X-API-Key": "test-secret"})
    assert ok.status_code == 200


def test_quality_validation(client):
    response = client.post("/api/jobs",
                           json={"url": YT_URL, "quality": "9999"})
    assert response.status_code == 422


def test_format_selector_nearest_lower():
    info = {"formats": [
        {"height": 1080, "width": 1920, "vcodec": "avc1"},
        {"height": 480, "width": 854, "vcodec": "avc1"},
    ]}
    selector = backend.build_format_selector("mp4", "720p", info)
    assert "height<=480" in selector
    assert backend.build_format_selector("mp3", "mp3-192") == "bestaudio/best"


def test_sanitize_filename():
    assert backend.sanitize_filename("../../etc/passwd", "mp4") == "etc passwd.mp4"
    assert backend.sanitize_filename("", "mp3") == "download.mp3"


def test_docs_route_redirects_to_api_docs():
    from fastapi.testclient import TestClient
    client = TestClient(backend.app, follow_redirects=False)
    for path in ("/docs", "/"):
        r = client.get(path)
        assert r.status_code in (302, 307), path
        assert r.headers["location"] == "/api/docs"
    assert "/docs" in backend._PUBLIC_PATHS
