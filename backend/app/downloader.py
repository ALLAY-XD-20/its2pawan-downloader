"""Download engine for Media Explorer Downloader (yt-dlp based).

Contract assumed from ``app.jobs`` (owned by another module, not touched here):

* ``get_job(job_id)`` -> job dict *or* job object (or ``None`` when missing)
* ``update_job(job_id, **fields)`` -> persists the given fields
* Job fields: ``id, url, quality, format, status, progress, filename,
  filepath, filesize, error, created_at, expires_at``

Status values written by this module: ``queued`` (worker), ``downloading``,
``processing``, ``completed``, ``failed``, ``expired`` (worker cleanup).
``progress`` is a float in the range 0-100. ``filesize`` is bytes (int).
``filepath`` is an absolute path string (the API layer should serve the file
through its own route and not expose this raw path to clients).
``expires_at`` is written in the same type as the job's existing
``created_at`` (epoch float / ISO string / datetime) so the store's
serialisation keeps working either way.

Environment knobs (all optional):
    DOWNLOAD_DIR               output root (default: ``backend/downloads``)
    MAX_FILESIZE_MB            reject downloads estimated above this (500)
    MAX_DURATION_SECONDS       reject media longer than this (7200, 0 = off)
    FILE_EXPIRY_HOURS          retention after completion (24)
    FFMPEG_LOCATION            path to ffmpeg binary/dir if not on PATH
    CONCURRENT_FRAGMENTS       yt-dlp fragment parallelism per job (4)

No DRM circumvention, no cookie/login extraction and no bot-check bypass:
private, login-walled or bot-checked media fails with a friendly message.
(The only cookie source honoured is an operator-owned ``YTDLP_COOKIES_FILE``
from ``app.config.settings``, matching ``app.main``; never user-supplied.)

Dual contract: this module also adapts to the API contract in
``backend/API_CONTRACT.md`` when that is what the store exposes --
``app.jobs.store`` (``store.get``/``store.list``) holding ``Job`` objects
with ``file_path``/``file_name``/``file_size``/``format_id`` fields and
``done``/``error``/``cancelled`` statuses, ``quality="audio"`` for mp3,
limits/paths from ``app.config.settings`` and URL re-validation via
``app.security.validate_url``. Field/status translation happens in
``update_job`` based on the shape of the job record, so both contracts work.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# --- status values -----------------------------------------------------------
STATUS_QUEUED = "queued"
STATUS_DOWNLOADING = "downloading"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_EXPIRED = "expired"

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_JOB_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class DownloadError(Exception):
    """A download failure whose message is safe to show to the user."""


# --- env helpers -------------------------------------------------------------
def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        logger.warning("Invalid %s=%r, using %s", name, os.environ.get(name), default)
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        logger.warning("Invalid %s=%r, using %s", name, os.environ.get(name), default)
        return default


def _settings():
    """``app.config.settings`` when present (API contract), else None."""
    try:
        from .config import settings  # type: ignore

        return settings
    except Exception:
        return None


def download_root() -> Path:
    """Root folder holding one sub-folder per job: ``downloads/{job_id}/``."""
    settings = _settings()
    if settings is not None and getattr(settings, "download_dir", None):
        root = Path(settings.download_dir).expanduser()
    else:
        configured = os.environ.get("DOWNLOAD_DIR", "").strip()
        root = (Path(configured).expanduser() if configured
                else _BACKEND_DIR / "downloads")
    if not root.is_absolute():
        root = (_BACKEND_DIR / root).resolve()
    return root


def max_filesize_bytes() -> int:
    settings = _settings()
    if settings is not None and getattr(settings, "max_file_size_bytes", None):
        return int(settings.max_file_size_bytes)
    # MAX_FILE_SIZE_MB is the API-contract name; MAX_FILESIZE_MB also accepted.
    mb = _env_float("MAX_FILE_SIZE_MB", 0) or _env_float("MAX_FILESIZE_MB", 500)
    return int(mb * 1024 * 1024) if mb > 0 else 0  # 0 = unlimited


def max_duration_seconds() -> int:
    settings = _settings()
    if settings is not None and getattr(settings, "max_duration_seconds", None):
        return max(0, int(settings.max_duration_seconds))
    return max(0, _env_int("MAX_DURATION_SECONDS", 7200))  # 0 = unlimited


def retention_seconds() -> float:
    return max(0.0, _env_float("FILE_EXPIRY_HOURS", 24) * 3600)


# --- job store access (defensive: dict or object, lazy import) ---------------
def _jobs_module():
    """Import ``app.jobs`` lazily.

    Lazy on purpose: ``app.jobs``/``app.main`` may import the worker to
    enqueue jobs, and the worker imports this module. Importing the store at
    module level would create a circular import.
    """
    try:
        from . import jobs  # type: ignore

        return jobs
    except Exception:
        import importlib

        for name in ("app.jobs", "jobs"):
            try:
                return importlib.import_module(name)
            except Exception:
                continue
        raise


def get_field(job: Any, name: str, default: Any = None) -> Any:
    if job is None:
        return default
    if isinstance(job, dict):
        return job.get(name, default)
    return getattr(job, name, default)


# Jobs handed to enqueue(job) directly, in case the store cannot be queried
# by id. Keyed by str(job.id).
_local_jobs: dict[str, Any] = {}


def register_job(job: Any) -> Optional[str]:
    job_id = get_field(job, "id")
    if job_id is None:
        return None
    _local_jobs[str(job_id)] = job
    return str(job_id)


def fetch_job(job_id: str) -> Any:
    """get_job(id) / store.get(id) / jobs.get(id), then the local registry."""
    job_id = str(job_id)
    try:
        module = _jobs_module()
    except Exception:
        module = None
    if module is not None:
        for getter in (getattr(module, "get_job", None),
                       getattr(getattr(module, "store", None), "get", None),
                       getattr(module, "get", None)):
            if callable(getter):
                job = getter(job_id)
                if job is not None:
                    return job
    return _local_jobs.get(job_id)


# Internal field name -> API-contract Job attribute name.
_FIELD_ALIASES = {
    "filename": "file_name",
    "filepath": "file_path",
    "filesize": "file_size",
}
# Internal status -> API-contract status (queued/downloading/processing same).
_STATUS_ALIASES = {
    STATUS_COMPLETED: "done",
    STATUS_FAILED: "error",
    STATUS_EXPIRED: "error",
}


def _is_api_job(job: Any) -> bool:
    """True for API-contract Job records (file_path/file_name attributes)."""
    if job is None:
        return False
    if isinstance(job, dict):
        return "file_path" in job or "file_name" in job
    return hasattr(job, "file_path") or hasattr(job, "file_name")


def _translate_fields(job: Any, fields: dict[str, Any]) -> dict[str, Any]:
    if not _is_api_job(job):
        return fields
    translated = {}
    for name, value in fields.items():
        if name == "status":
            value = _STATUS_ALIASES.get(str(value), value)
        elif name == "expires_at":
            continue  # API-contract Job has no expiry field; cleanup by age
        translated[_FIELD_ALIASES.get(name, name)] = value
    if fields.get("status") == STATUS_EXPIRED and "error" not in translated:
        translated["error"] = "This download has expired. Please download it again."
    return translated


def update_job(job_id: str, **fields: Any) -> None:
    """Persist fields; a store hiccup must never crash a running download."""
    job_id = str(job_id)
    try:
        job = fetch_job(job_id)
    except Exception:
        job = _local_jobs.get(job_id)
    translated = _translate_fields(job, fields)
    try:
        module = _jobs_module()
        updater = getattr(module, "update_job", None)
        if callable(updater) and not _is_api_job(job):
            updater(job_id, **translated)
            return
    except Exception:
        logger.exception("update_job failed for job %s fields=%s", job_id, fields)
        return
    # API-contract style: mutate the Job object in place, then touch().
    if job is None:
        logger.warning("update_job: job %s not found", job_id)
        return
    for name, value in translated.items():
        if isinstance(job, dict):
            job[name] = value
        elif hasattr(job, name):
            setattr(job, name, value)
    touch = getattr(job, "touch", None)
    if callable(touch):
        touch()


# --- filename / path safety --------------------------------------------------
def sanitize_filename(name: str, fallback: str = "download") -> str:
    """Make a title safe as a single filename (keeps readable Unicode)."""
    name = unicodedata.normalize("NFC", str(name or ""))
    # Path separators and Windows-reserved characters.
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    # Reserved Windows device names.
    if name.split(".")[0].upper() in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        name = f"{name}_file"
    # Keep the extension intact while capping total length (bytes, ext4-safe).
    stem, dot, ext = name.rpartition(".")
    if not dot or len(ext) > 10 or " " in ext:
        stem, ext = name, ""
    ext_part = f".{ext}" if ext else ""
    budget = 180 - len(ext_part.encode("utf-8"))
    while len(stem.encode("utf-8")) > budget and stem:
        stem = stem[:-1]
    stem = stem.strip(" .")
    return f"{stem}{ext_part}" if stem else f"{fallback}{ext_part}"


def safe_job_dir_name(job_id: Any) -> str:
    """Job ids are assumed to be uuid-like; strip anything path-unsafe."""
    cleaned = _JOB_ID_SAFE.sub("_", str(job_id)).strip("._")
    if not cleaned:
        raise DownloadError("Invalid job id.")
    return cleaned


def job_dir(job_id: Any, create: bool = False) -> Path:
    root = download_root()
    path = (root / safe_job_dir_name(job_id)).resolve()
    if root.resolve() not in path.parents:  # defence in depth vs traversal
        raise DownloadError("Invalid job id.")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


# --- quality / format parsing ------------------------------------------------
def normalize_format(raw: Any) -> str:
    fmt = str(raw or "mp4").strip().lower().lstrip(".")
    if fmt in {"mp3", "audio", "m4a", "aac", "ogg", "opus", "wav"}:
        return "mp3"
    return "mp4"  # mp4 / video / anything else -> video


def parse_height(quality: Any) -> Optional[int]:
    """'720p' / '720' / 720 -> 720. 'best'/'auto'/None -> None (no cap)."""
    if quality is None:
        return None
    if isinstance(quality, (int, float)):
        value = int(quality)
        return value if 144 <= value <= 4320 else None
    text = str(quality).strip().lower()
    if text in {"", "best", "auto", "highest", "max", "original"}:
        return None
    match = re.search(r"(\d{3,4})\s*p?\b", text)
    if match:
        value = int(match.group(1))
        return value if 144 <= value <= 4320 else None
    return None


def parse_bitrate(quality: Any) -> int:
    """'320kbps' / '192' / 128 -> kbps, clamped to 64-320. Default 192."""
    value: Optional[int] = None
    if isinstance(quality, (int, float)):
        value = int(quality)
    elif quality is not None:
        text = str(quality).strip().lower()
        if text in {"best", "highest", "max"}:
            return 320
        match = re.search(r"(\d{2,3})\s*(?:kbps|k)?\b", text)
        if match:
            value = int(match.group(1))
    # None, or a video height (e.g. 720) passed for an mp3 job: use default.
    if value is None or value > 320:
        return 192
    return max(64, min(320, value))


def build_format_selector(fmt: str, quality: Any) -> str:
    """yt-dlp format selector.

    For video the height cap makes yt-dlp pick the nearest resolution at or
    below the requested one automatically (e.g. 720p requested, only 1080p
    and 480p exist -> 480p). The trailing fallbacks only fire when *nothing*
    at/below the cap exists, so the job still succeeds with the smallest
    available stream instead of failing outright.
    """
    if fmt == "mp3":
        return "bestaudio/best"
    height = parse_height(quality)
    if height is None:
        return (
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo+bestaudio/best[ext=mp4]/best"
        )
    h = height
    return (
        f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={h}]+bestaudio/"
        f"best[height<={h}][ext=mp4]/best[height<={h}]/"
        "bestvideo+bestaudio/best"
    )


# --- time handling (epoch / ISO string / datetime all accepted) --------------
def parse_time(value: Any) -> Optional[float]:
    """Return epoch seconds for epoch/ISO/datetime inputs, else None."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # Tolerate millisecond epochs.
        return value / 1000.0 if value > 10**12 else float(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, str):
        text = value.strip()
        try:
            return float(text)
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def format_expiry(like_value: Any, epoch: float) -> Any:
    """Render ``epoch`` in the same type as the job's existing timestamp."""
    if isinstance(like_value, datetime):
        tz = like_value.tzinfo or timezone.utc
        return datetime.fromtimestamp(epoch, tz=tz)
    if isinstance(like_value, str) and parse_time(like_value) is not None \
            and not re.fullmatch(r"\d+(\.\d+)?", like_value.strip()):
        return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
    if isinstance(like_value, int):
        return int(epoch)
    return float(epoch)


# --- friendly errors ---------------------------------------------------------
_ERROR_RULES: list[tuple[tuple[str, ...], str]] = [
    (("drm", "protected content", "widevine"),
     "This media is DRM-protected and cannot be downloaded."),
    (("private video", "this video is private", "private"),
     "This video is private, so it cannot be downloaded."),
    (("sign in to confirm your age", "age-restricted", "age restricted",
      "inappropriate for some users"),
     "This video is age-restricted and needs a signed-in account, so it "
     "cannot be downloaded here."),
    (("sign in to confirm you're not a bot", "sign in to confirm you’re not a bot",
      "not a bot", "bot check", "captcha", "unusual traffic",
      "too many requests", "http error 429"),
     "The site is asking for a bot check right now. Please try again after "
     "some time."),
    (("login required", "sign in", "log in", "authentication",
      "members-only", "members only", "join this channel", "premium",
      "paid", "purchase", "rent"),
     "This media needs a logged-in or paid account, so it cannot be "
     "downloaded here."),
    (("video unavailable", "not available", "removed", "deleted",
      "does not exist", "404", "http error 404"),
     "This video is unavailable or has been removed."),
    (("not available in your country", "blocked it in your country",
      "geo", "region"),
     "This video is not available in this region."),
    (("live event", "is live", "premieres", "upcoming", "scheduled"),
     "Live or upcoming streams cannot be downloaded. Try again after the "
     "stream ends."),
    (("requested format is not available", "no video formats", "no formats"),
     "No downloadable format was found for this link. Try a different "
     "quality."),
    (("unsupported url", "is not a valid url", "no suitable extractor"),
     "This link is not supported. Please check the URL and try again."),
    (("timed out", "timeout", "connection", "network", "temporary failure",
      "name resolution", "eof occurred"),
     "Network problem while downloading. Please try again."),
    (("ffmpeg", "ffprobe", "postprocessing", "conversion failed"),
     "The file downloaded but could not be converted. Please try again."),
    (("file is larger than", "max-filesize", "too large"),
     "This file is larger than the allowed size limit. Try a lower quality."),
]


def friendly_error(exc: BaseException | str) -> str:
    text = str(exc or "").strip()
    lowered = text.lower()
    for needles, message in _ERROR_RULES:
        if any(needle in lowered for needle in needles):
            return message
    # Strip yt-dlp's "ERROR: [extractor] id:" prefix noise, cap length.
    cleaned = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?(\S+:\s*)?", "", text)
    cleaned = cleaned.splitlines()[0].strip() if cleaned else ""
    if cleaned and len(cleaned) <= 200 and "traceback" not in cleaned.lower():
        return f"Download failed: {cleaned}"
    return "Download failed. Please check the link and try again."


# --- yt-dlp integration ------------------------------------------------------
def _load_yt_dlp():
    try:
        import yt_dlp
    except ImportError as exc:
        raise DownloadError(
            "Downloader engine (yt-dlp) is not installed on the server."
        ) from exc
    return yt_dlp


def _ffmpeg_available() -> bool:
    location = os.environ.get("FFMPEG_LOCATION", "").strip()
    if location:
        path = Path(location)
        return path.is_file() or (path / "ffmpeg").exists()
    return shutil.which("ffmpeg") is not None


def _base_opts(job_id: str, out_dir: Path) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "outtmpl": str(out_dir / "%(title)s [%(id)s].%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "concurrent_fragment_downloads": max(
            1, _env_int("CONCURRENT_FRAGMENTS", 4)
        ),
        "windowsfilenames": True,  # yt-dlp also strips path separators
        # No browser-profile cookies and no login automation: login and bot
        # checks are reported to the user, never bypassed. The single
        # exception is an operator-owned cookies file configured by the
        # server owner (YTDLP_COOKIES_FILE), same as app.main's /api/info.
    }
    settings = _settings()
    cookies = ""
    if settings is not None:
        cookies = str(getattr(settings, "ytdlp_cookies_file", "") or "")
    cookies = cookies or os.environ.get("YTDLP_COOKIES_FILE", "").strip()
    if cookies and Path(cookies).is_file():
        opts["cookiefile"] = cookies
    limit = max_filesize_bytes()
    if limit:
        opts["max_filesize"] = limit
    ffmpeg_location = os.environ.get("FFMPEG_LOCATION", "").strip()
    if ffmpeg_location:
        opts["ffmpeg_location"] = ffmpeg_location
    return opts


def _probe(yt_dlp, url: str, opts: dict[str, Any]) -> dict[str, Any]:
    """Fetch metadata only, to enforce duration/size/live rules up front."""
    probe_opts = {k: v for k, v in opts.items()
                  if k not in {"outtmpl", "max_filesize"}}
    probe_opts.update({"skip_download": True, "extract_flat": False})
    with yt_dlp.YoutubeDL(probe_opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise DownloadError("Could not read this link. Please check the URL.")
    if info.get("_type") == "playlist" or info.get("entries"):
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise DownloadError("No downloadable video found at this link.")
        info = entries[0]
    return info


def _revalidate_url(url: str) -> str:
    """Re-check the URL against app.security's allowlist when available."""
    try:
        from .security import URLValidationError, validate_url  # type: ignore
    except Exception:
        return url
    try:
        return validate_url(url)
    except URLValidationError as exc:
        raise DownloadError(str(exc)) from exc


def _find_format(info: dict[str, Any], format_id: str) -> Optional[dict]:
    for entry in info.get("formats") or []:
        if isinstance(entry, dict) and str(entry.get("format_id")) == format_id:
            return entry
    return None


def _selector_for_format_id(info: dict[str, Any], format_id: str,
                            fmt: str) -> str:
    """Explicit format_id (from /api/info) wins over quality."""
    entry = _find_format(info, format_id)
    if entry is None:
        raise DownloadError(
            "The selected format is no longer available. "
            "Please fetch the link again and retry."
        )
    if fmt == "mp3":
        return format_id
    has_video = str(entry.get("vcodec") or "none") != "none"
    has_audio = str(entry.get("acodec") or "none") != "none"
    if has_video and not has_audio:
        return f"{format_id}+bestaudio/{format_id}"
    return format_id


def _format_id_size(info: dict[str, Any], format_id: str) -> Optional[int]:
    entry = _find_format(info, format_id)
    if entry is None:
        return None
    size = entry.get("filesize") or entry.get("filesize_approx")
    total = int(size) if isinstance(size, (int, float)) and size > 0 else 0
    has_audio = str(entry.get("acodec") or "none") != "none"
    if not has_audio:  # bestaudio will be merged in; add the largest audio
        audio_sizes = [
            f.get("filesize") or f.get("filesize_approx") or 0
            for f in info.get("formats") or []
            if isinstance(f, dict)
            and str(f.get("vcodec") or "none") == "none"
            and str(f.get("acodec") or "none") != "none"
        ]
        total += int(max(audio_sizes, default=0))
    return total or None


def _fill_metadata(job_id: str, job: Any, info: dict[str, Any]) -> None:
    """Fill title/thumbnail/duration when the record has those fields."""
    fields: dict[str, Any] = {}
    for name in ("title", "thumbnail", "duration"):
        value = info.get(name)
        if value is None:
            continue
        if isinstance(job, dict):
            if name in job:
                fields[name] = value
        elif hasattr(job, name):
            fields[name] = value
    if fields:
        update_job(job_id, **fields)


def _discard_output(job_id: str) -> None:
    """Remove the whole job folder (cancelled/deleted jobs keep nothing)."""
    try:
        folder = job_dir(job_id)
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
    except Exception:
        logger.exception("Could not discard output for job %s", job_id)


def _validate_info(info: dict[str, Any],
                   estimate: Optional[int] = None) -> None:
    if info.get("is_live") or info.get("live_status") in {
        "is_live", "is_upcoming", "post_live",
    }:
        raise DownloadError(
            "Live or upcoming streams cannot be downloaded. Try again after "
            "the stream ends."
        )
    availability = str(info.get("availability") or "").lower()
    if availability == "private":
        raise DownloadError("This video is private, so it cannot be downloaded.")
    if availability in {"premium_only", "subscriber_only", "needs_auth"}:
        raise DownloadError(
            "This media needs a logged-in or paid account, so it cannot be "
            "downloaded here."
        )

    duration = info.get("duration")
    limit = max_duration_seconds()
    if limit and isinstance(duration, (int, float)) and duration > limit:
        raise DownloadError(
            f"This media is longer than the {limit // 60}-minute limit."
        )

    size_limit = max_filesize_bytes()
    if size_limit:
        estimate = estimate if estimate is not None else _estimate_size(info)
        if estimate and estimate > size_limit:
            raise DownloadError(
                "This file is larger than the "
                f"{size_limit // (1024 * 1024)} MB size limit. "
                "Try a lower quality."
            )


def _estimate_size(info: dict[str, Any]) -> Optional[int]:
    requested = info.get("requested_formats") or []
    sizes = [
        f.get("filesize") or f.get("filesize_approx")
        for f in requested if isinstance(f, dict)
    ]
    sizes = [s for s in sizes if isinstance(s, (int, float)) and s > 0]
    if sizes:
        return int(sum(sizes))
    for key in ("filesize", "filesize_approx"):
        value = info.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    return None


class _Cancelled(Exception):
    """Raised inside hooks when the job was cancelled/deleted mid-download."""


def _is_cancelled(job_id: str) -> bool:
    try:
        job = fetch_job(job_id)
    except Exception:
        return False
    if job is None:
        return True  # deleted from the store
    return str(get_field(job, "status") or "").lower() == "cancelled"


class _ProgressReporter:
    """Throttled progress-hook -> update_job(progress=...) bridge."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self._last_percent = -1.0
        self._last_sent = 0.0
        self._processing_sent = False

    def hook(self, data: dict[str, Any]) -> None:
        if _is_cancelled(self.job_id):
            raise _Cancelled()
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            done = data.get("downloaded_bytes") or 0
            if not total:
                return
            percent = min(99.0, max(0.0, done * 100.0 / total))
            now = time.monotonic()
            if percent - self._last_percent < 1.0 and now - self._last_sent < 1.0:
                return
            self._last_percent, self._last_sent = percent, now
            update_job(self.job_id, status=STATUS_DOWNLOADING,
                       progress=round(percent, 1))
        elif status == "finished":
            self._to_processing()

    def postprocessor_hook(self, data: dict[str, Any]) -> None:
        if data.get("status") == "started":
            self._to_processing()

    def _to_processing(self) -> None:
        if not self._processing_sent:
            self._processing_sent = True
            update_job(self.job_id, status=STATUS_PROCESSING, progress=99.0)


def _find_output_file(out_dir: Path, info: Optional[dict[str, Any]]) -> Optional[Path]:
    candidates: list[Path] = []
    for entry in (info or {}).get("requested_downloads") or []:
        filepath = entry.get("filepath") if isinstance(entry, dict) else None
        if filepath:
            candidates.append(Path(filepath))
    if (info or {}).get("filepath"):
        candidates.append(Path(info["filepath"]))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    files = [
        p for p in out_dir.iterdir()
        if p.is_file()
        and not p.name.endswith((".part", ".ytdl", ".temp", ".tmp"))
        and ".part-" not in p.name
    ]
    if not files:
        return None
    return max(files, key=lambda p: (p.stat().st_size, p.stat().st_mtime))


def _finalise_file(path: Path, out_dir: Path, title: str, fmt: str) -> Path:
    """Rename to a sanitised ``Title.ext`` inside the job folder."""
    expected_ext = f".{fmt}"
    stem = sanitize_filename(title or "download", fallback="download")
    stem = Path(stem).stem or "download"
    ext = path.suffix.lower() or expected_ext
    target = out_dir / sanitize_filename(f"{stem}{ext}")
    if target.resolve() == path.resolve():
        return path
    counter = 1
    while target.exists():
        target = out_dir / sanitize_filename(f"{stem} ({counter}){ext}")
        counter += 1
    path.replace(target)
    return target


def _clean_partials(out_dir: Path) -> None:
    if not out_dir.is_dir():
        return
    for path in out_dir.iterdir():
        if path.is_file() and (
            path.name.endswith((".part", ".ytdl", ".temp", ".tmp"))
            or ".part-" in path.name
        ):
            path.unlink(missing_ok=True)


# --- main entry point --------------------------------------------------------
def download_job(job_id: str) -> bool:
    """Download one job end to end. Returns True on success.

    Never raises for expected failures: the job row is updated with
    ``status='failed'`` and a user-friendly ``error`` instead.
    """
    job_id = str(job_id)
    try:
        job = fetch_job(job_id)
    except Exception:
        logger.exception("get_job failed for job %s", job_id)
        return False
    if job is None:
        logger.warning("download_job: job %s not found", job_id)
        return False

    url = str(get_field(job, "url") or "").strip()
    quality = get_field(job, "quality")
    format_id = get_field(job, "format_id")
    format_id = str(format_id).strip() if format_id else None
    raw_format = get_field(job, "format")
    if raw_format:
        fmt = normalize_format(raw_format)
    elif str(quality or "").strip().lower() == "audio":
        fmt = "mp3"  # API contract: quality="audio" means mp3 extract
    else:
        fmt = "mp4"

    try:
        if _is_cancelled(job_id):
            raise _Cancelled()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise DownloadError("Please provide a valid http(s) link.")
        url = _revalidate_url(url)
        if not _ffmpeg_available():
            raise DownloadError(
                "ffmpeg is not available on the server, so downloads "
                "cannot be processed right now."
            )

        out_dir = job_dir(job_id, create=True)
        update_job(job_id, status=STATUS_DOWNLOADING, progress=0.0, error=None)

        yt_dlp = _load_yt_dlp()
        opts = _base_opts(job_id, out_dir)
        # With an explicit format_id we must probe unrestricted first, to
        # see whether that format already carries audio.
        if format_id:
            opts["format"] = ("bestaudio/best" if fmt == "mp3"
                              else "bestvideo+bestaudio/best")
        else:
            opts["format"] = build_format_selector(fmt, quality)
        if fmt == "mp3":
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": str(parse_bitrate(quality)),
            }]
        else:
            opts["merge_output_format"] = "mp4"
            opts["postprocessors"] = [{
                "key": "FFmpegVideoRemuxer",
                "preferedformat": "mp4",  # yt-dlp's own (mis)spelling
            }]

        info = _probe(yt_dlp, url, opts)
        if _is_cancelled(job_id):
            raise _Cancelled()
        if format_id:
            opts["format"] = _selector_for_format_id(info, format_id, fmt)
            # 0 = size unknown for the chosen format; don't fall back to
            # the best-format estimate, the post-download check still runs.
            _validate_info(info,
                           estimate=_format_id_size(info, format_id) or 0)
        else:
            _validate_info(info)
        title = str(info.get("title") or "download")
        _fill_metadata(job_id, job, info)

        reporter = _ProgressReporter(job_id)
        opts["progress_hooks"] = [reporter.hook]
        opts["postprocessor_hooks"] = [reporter.postprocessor_hook]

        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.extract_info(url, download=True)

        if _is_cancelled(job_id):
            raise _Cancelled()

        output = _find_output_file(out_dir, result if isinstance(result, dict) else info)
        if output is None or output.stat().st_size == 0:
            raise DownloadError(
                "Download finished but no file was produced. Please try again."
            )

        size_limit = max_filesize_bytes()
        if size_limit and output.stat().st_size > size_limit:
            output.unlink(missing_ok=True)
            raise DownloadError(
                "This file is larger than the "
                f"{size_limit // (1024 * 1024)} MB size limit. "
                "Try a lower quality."
            )

        final = _finalise_file(output, out_dir, title, fmt)
        _clean_partials(out_dir)
        expires_epoch = time.time() + retention_seconds()
        completion: dict[str, Any] = dict(
            status=STATUS_COMPLETED,
            progress=100.0,
            filename=final.name,
            filepath=str(final.resolve()),
            filesize=final.stat().st_size,
            error=None,
            expires_at=format_expiry(get_field(job, "created_at"), expires_epoch),
        )
        if _is_api_job(job):
            completion["ext"] = final.suffix.lstrip(".").lower() or fmt
            completion["title"] = title
        update_job(job_id, **completion)
        logger.info("Job %s completed: %s (%s bytes)",
                    job_id, final.name, final.stat().st_size)
        return True

    except _Cancelled:
        logger.info("Job %s cancelled/deleted; removing partial output", job_id)
        _discard_output(job_id)
        return False
    except DownloadError as exc:
        if _is_cancelled(job_id):
            _discard_output(job_id)
            return False
        _fail(job_id, str(exc))
        return False
    except Exception as exc:  # yt_dlp DownloadError and anything unexpected
        if _is_cancelled(job_id):
            _discard_output(job_id)
            return False
        logger.exception("Job %s failed", job_id)
        _fail(job_id, friendly_error(exc))
        return False


def _fail(job_id: str, message: str) -> None:
    try:
        _clean_partials(job_dir(job_id))
    except Exception:
        logger.exception("Partial cleanup failed for job %s", job_id)
    update_job(job_id, status=STATUS_FAILED, error=message)
