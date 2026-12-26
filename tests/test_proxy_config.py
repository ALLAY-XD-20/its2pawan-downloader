"""Tests for the Vercel -> VPS IP proxy config and 48h auto-cleaner."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def test_vercel_rewrite_proxies_api_to_fixed_vps_ip():
    config = json.loads((ROOT / "vercel.json").read_text())
    rewrites = config["rewrites"]
    # Docs page route is preserved before the generic proxy.
    assert rewrites[0] == {"source": "/docs", "destination": "/api-docs"}
    assert rewrites[1] == {"source": "/api/docs", "destination": "/api-docs"}
    assert rewrites[2] == {
        "source": "/api/:path*",
        "destination": "http://5.83.134.130:8000/api/:path*",
    }
    # Lite functions live at api/lite/*: Vercel filesystem/functions take
    # precedence over rewrites, so /api/lite/* hits the function while
    # every other /api/* path still rewrites to the VPS.
    assert config["functions"] == {"api/lite/*.py": {"maxDuration": 30}}
    for name in ("health.py", "info.py", "download.py"):
        assert (ROOT / "api" / "lite" / name).is_file()
        assert (ROOT / "lite-api" / name).is_file()


def test_install_script_is_idempotent_fix():
    script = (ROOT / "install-backend.sh").read_text()
    assert "set_env HOST 0.0.0.0" in script
    assert "set_env FILE_EXPIRY_HOURS 48" in script
    assert 'ufw allow "$PORT/tcp"' in script
    assert "systemctl restart its2pawan-downloader" in script


def test_file_expiry_default_is_48_hours(monkeypatch):
    monkeypatch.delenv("FILE_EXPIRY_HOURS", raising=False)
    import backend

    assert backend.Settings().file_expiry_hours == 48.0


def test_cleanup_deletes_job_file_and_folder_after_48h(tmp_path, monkeypatch):
    import backend

    monkeypatch.setattr(backend.settings, "download_dir", tmp_path)
    monkeypatch.setattr(backend.settings, "file_expiry_hours", 48.0)
    backend.store._jobs.clear()

    old_job = backend.store.create(
        "https://www.youtube.com/watch?v=old", "720p", "mp4", None)
    old_dir = tmp_path / old_job.id
    old_dir.mkdir()
    old_file = old_dir / "video.mp4"
    old_file.write_bytes(b"x")
    old_job.status = "done"
    old_job.file_path = str(old_file)
    old_job.updated_at = datetime.now(timezone.utc) - timedelta(hours=49)

    fresh_job = backend.store.create(
        "https://www.youtube.com/watch?v=new", "720p", "mp4", None)
    fresh_job.status = "done"

    orphan = tmp_path / "orphan-from-previous-process"
    orphan.mkdir()
    (orphan / "video.mp4").write_bytes(b"x")
    old_time = time.time() - 49 * 3600
    os.utime(orphan, (old_time, old_time))

    removed = backend.cleanup_expired()

    assert removed >= 2
    assert backend.store.get(old_job.id) is None
    assert not old_dir.exists()
    assert not orphan.exists()
    assert backend.store.get(fresh_job.id) is not None
    backend.store._jobs.clear()
