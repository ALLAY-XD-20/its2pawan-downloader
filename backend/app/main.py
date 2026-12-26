"""Media Explorer Downloader — FastAPI backend.

Run from backend/:  uvicorn app.main:app --host 0.0.0.0 --port 8000
Contract for the frontend and the download worker: ../API_CONTRACT.md
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from .config import settings
from .jobs import ACTIVE_STATUSES, Job, Quality, store
from .security import RateLimiter, URLValidationError, validate_url

logger = logging.getLogger(__name__)

# --- Worker integration point -------------------------------------------------
# The download worker lives in app/queue.py and must expose enqueue(job).
# Until it exists, jobs are accepted and stay "queued" (see API_CONTRACT.md).
try:
    from . import queue as job_queue  # type: ignore[attr-defined]
except ImportError:
    job_queue = None  # type: ignore[assignment]


def enqueue_job(job: Job) -> None:
    if job_queue is not None and hasattr(job_queue, "enqueue"):
        job_queue.enqueue(job)
    else:
        logger.warning("app.queue.enqueue not available; job %s stays queued", job.id)


# --- App ----------------------------------------------------------------------
app = FastAPI(title=settings.app_name, version=settings.version)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

_rate_limiter = RateLimiter(settings.rate_limit_requests, settings.rate_limit_window_seconds)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.url.path != "/api/health":
        client_ip = request.client.host if request.client else "unknown"
        allowed, retry_after = _rate_limiter.check(client_ip)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please try again shortly."},
                headers={"Retry-After": str(retry_after)},
            )
    return await call_next(request)


# --- Schemas ------------------------------------------------------------------
class InfoRequest(BaseModel):
    url: str = Field(..., max_length=2048, examples=["https://www.youtube.com/watch?v=dQw4w9WgXcQ"])

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        try:
            return validate_url(value)
        except URLValidationError as exc:
            raise ValueError(str(exc)) from exc


class JobCreateRequest(InfoRequest):
    quality: str = "best"
    format: str = "mp4"
    format_id: Optional[str] = Field(default=None, max_length=100)

    @field_validator("quality", mode="before")
    @classmethod
    def _norm_quality(cls, v):
        v = str(v).strip().lower()
        if v.isdigit():
            v = v + "p"
        allowed = {"best","1080p","720p","480p","360p","240p","144p","audio","mp3-128","mp3-192","mp3-320"}
        if v not in allowed:
            raise ValueError("Unsupported quality. Use 144-1080, best, audio or mp3-128/192/320.")
        return v

    @field_validator("format", mode="before")
    @classmethod
    def _norm_format(cls, v):
        v = str(v or "mp4").strip().lower()
        if v not in {"mp4", "mp3"}:
            raise ValueError("format must be mp4 or mp3")
        return v


class FormatInfo(BaseModel):
    format_id: str
    ext: Optional[str] = None
    resolution: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    vcodec: Optional[str] = None
    acodec: Optional[str] = None
    filesize: Optional[int] = None
    format_note: Optional[str] = None
    tbr: Optional[float] = None


class MediaInfo(BaseModel):
    id: Optional[str] = None
    title: Optional[str] = None
    uploader: Optional[str] = None
    thumbnail: Optional[str] = None
    duration: Optional[float] = None
    view_count: Optional[int] = None
    webpage_url: Optional[str] = None
    extractor: Optional[str] = None
    platform: Optional[str] = None
    formats: list[FormatInfo] = []


# --- yt-dlp info extraction ----------------------------------------------------
def _ytdlp_options() -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 15,
        # No DRM circumvention, no login automation: yt-dlp defaults only.
    }
    # Optional operator-owned cookies file (env only, never via the API).
    if settings.ytdlp_cookies_file and Path(settings.ytdlp_cookies_file).is_file():
        opts["cookiefile"] = settings.ytdlp_cookies_file
    return opts


def _extract_info(url: str) -> dict:
    """Blocking yt-dlp call; run via asyncio.to_thread."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise HTTPException(503, "yt-dlp is not installed on the server.") from exc
    try:
        with yt_dlp.YoutubeDL(_ytdlp_options()) as ydl:
            info = ydl.extract_info(url, download=False)
    except HTTPException:
        raise
    except Exception as exc:  # yt_dlp.utils.DownloadError and friends
        message = re.sub(r"\s+", " ", str(exc)).strip()[:300]
        raise HTTPException(422, f"Could not read this link. {message}") from exc
    if not info:
        raise HTTPException(422, "No media found at this link.")
    # Playlists are disabled, but guard anyway: take the first entry.
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise HTTPException(422, "No media found at this link.")
        info = entries[0]
    return info


def _public_formats(info: dict) -> list[FormatInfo]:
    """Sanitised format list — direct stream URLs are never exposed."""
    formats: list[FormatInfo] = []
    for fmt in info.get("formats") or []:
        if fmt.get("protocol") == "mhtml" or fmt.get("vcodec") == "none" and fmt.get("acodec") == "none":
            continue  # storyboards / empty entries
        if not fmt.get("format_id"):
            continue
        formats.append(
            FormatInfo(
                format_id=str(fmt["format_id"]),
                ext=fmt.get("ext"),
                resolution=fmt.get("resolution"),
                width=fmt.get("width"),
                height=fmt.get("height"),
                fps=fmt.get("fps"),
                vcodec=fmt.get("vcodec"),
                acodec=fmt.get("acodec"),
                filesize=fmt.get("filesize") or fmt.get("filesize_approx"),
                format_note=fmt.get("format_note"),
                tbr=fmt.get("tbr"),
            )
        )
    return formats[:100]


# --- Endpoints ------------------------------------------------------------------
@app.get("/api/health")
async def health() -> dict:
    try:
        import yt_dlp  # noqa: F401

        ytdlp_available = True
    except ImportError:
        ytdlp_available = False
    return {
        "status": "ok",
        "version": settings.version,
        "yt_dlp_available": ytdlp_available,
        "worker_available": job_queue is not None and hasattr(job_queue, "enqueue"),
        "jobs": store.count(),
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/info", response_model=MediaInfo)
async def media_info(payload: InfoRequest) -> MediaInfo:
    info = await asyncio.to_thread(_extract_info, payload.url)
    duration = info.get("duration")
    if duration and duration > settings.max_duration_seconds:
        raise HTTPException(
            422,
            f"Video is too long (max {settings.max_duration_seconds // 60} minutes).",
        )
    return MediaInfo(
        id=info.get("id"),
        title=info.get("title"),
        uploader=info.get("uploader") or info.get("channel"),
        thumbnail=info.get("thumbnail"),
        duration=duration,
        view_count=info.get("view_count"),
        webpage_url=info.get("webpage_url") or payload.url,
        extractor=info.get("extractor_key") or info.get("extractor"),
        platform=(info.get("extractor_key") or info.get("extractor") or "").lower() or None,
        formats=_public_formats(info),
    )


@app.post("/api/jobs", status_code=202)
async def create_job(payload: JobCreateRequest) -> dict:
    fmt = "mp3" if (payload.format == "mp3" or str(payload.quality).startswith("mp3") or payload.quality == "audio") else "mp4"
    job = store.create(url=payload.url, quality=payload.quality, format_id=payload.format_id, format=fmt)
    try:
        enqueue_job(job)
    except Exception as exc:  # worker refused the job
        job.status = "error"
        job.error = "Could not start the download. Please try again."
        job.touch()
        logger.exception("enqueue failed for job %s: %s", job.id, exc)
    return job.to_dict()


@app.get("/api/jobs")
async def list_jobs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: Optional[str] = Query(None),
) -> dict:
    jobs = store.list(limit=limit, offset=offset, status=status)
    return {"jobs": [job.to_dict() for job in jobs], "total": store.count()}


def _get_job_or_404(job_id: str) -> Job:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(404, "Job not found.")
    return job


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict:
    return _get_job_or_404(job_id).to_dict()


@app.get("/api/jobs/{job_id}/file")
async def download_file(job_id: str) -> FileResponse:
    job = _get_job_or_404(job_id)
    if job.status != "done" or not job.file_path:
        raise HTTPException(409, f"File is not ready (status: {job.status}).")
    # Path-traversal guard: the file must live inside DOWNLOAD_DIR.
    download_root = settings.download_dir.resolve()
    file_path = Path(job.file_path).resolve()
    if download_root not in file_path.parents or not file_path.is_file():
        raise HTTPException(404, "File no longer exists on the server.")
    media_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    return FileResponse(
        file_path,
        media_type=media_type,
        filename=job.file_name or file_path.name,
    )


@app.delete("/api/jobs/{job_id}", status_code=204)
async def delete_job(job_id: str) -> None:
    job = _get_job_or_404(job_id)
    if job.status in ACTIVE_STATUSES:
        # Let the worker observe the cancellation and stop; it must not
        # write a finished file for a cancelled/deleted job.
        job.status = "cancelled"
        job.touch()
        store.delete(job_id)
        return None
    store.delete(job_id)
    if job.file_path:
        download_root = settings.download_dir.resolve()
        file_path = Path(job.file_path).resolve()
        if download_root in file_path.parents:
            file_path.unlink(missing_ok=True)
    return None
