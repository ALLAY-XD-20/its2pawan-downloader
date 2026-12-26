"""In-memory job store.

This is the shared contract between the API (main.py) and the download
worker (app/queue.py, see API_CONTRACT.md). The worker mutates the Job
objects held here; the API only reads them. Single-process only.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

JobStatus = Literal["queued", "downloading", "processing", "done", "error", "cancelled"]
Quality = Literal["best","1080p","720p","480p","360p","240p","144p","audio","mp3-128","mp3-192","mp3-320"]

ACTIVE_STATUSES: frozenset[str] = frozenset({"downloading", "processing"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Job:
    url: str
    quality: Quality = "best"
    format_id: Optional[str] = None
    format: str = "mp4"
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: JobStatus = "queued"
    progress: float = 0.0  # 0..100
    title: Optional[str] = None
    thumbnail: Optional[str] = None
    duration: Optional[float] = None  # seconds
    ext: Optional[str] = None
    file_path: Optional[str] = None  # server-side only, never sent to clients
    file_name: Optional[str] = None
    file_size: Optional[int] = None  # bytes
    error: Optional[str] = None
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)

    def touch(self) -> None:
        self.updated_at = _now()

    def to_dict(self) -> dict:
        """Public representation (no server file path)."""
        return {
            "id": self.id,
            "url": self.url,
            "quality": self.quality,
            "format_id": self.format_id,
            "status": self.status,
            "progress": round(max(0.0, min(100.0, self.progress)), 1),
            "title": self.title,
            "thumbnail": self.thumbnail,
            "duration": self.duration,
            "ext": self.ext,
            "file_name": self.file_name,
            "filename": self.file_name,
            "format": self.format,
            "file_size": self.file_size,
            "filesize": self.file_size,
            "error": self.error,
            "download_url": f"/api/jobs/{self.id}/file" if self.status == "done" else None,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class JobStore:
    """Thread-safe dict of jobs, newest first when listed."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def create(self, url: str, quality: Quality = "best",
               format_id: Optional[str] = None, format: str = "mp4") -> Job:
        job = Job(url=url, quality=quality, format_id=format_id, format=format)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, limit: int = 50, offset: int = 0,
             status: Optional[str] = None) -> list[Job]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
        if status:
            jobs = [j for j in jobs if j.status == status]
        return jobs[offset:offset + limit]

    def count(self) -> int:
        with self._lock:
            return len(self._jobs)

    def delete(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.pop(job_id, None)


# Process-wide singleton shared by API and worker.
store = JobStore()
