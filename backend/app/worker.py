"""Background job queue / worker pool for Media Explorer Downloader.

Usage from ``app.main`` / ``app.jobs`` (owned by another module):

    from app.worker import enqueue, start_worker

    start_worker()          # once, at app startup (enqueue also auto-starts)
    enqueue(job_id)         # -> True if queued, False if already active/done
    enqueue(job)            # a Job object/dict is accepted too (API contract:
                            # main.py expects app.queue.enqueue(job); a
                            # one-line queue.py shim re-exporting this
                            # enqueue, or importing worker in main, wires it)

Design:
* ``queue.Queue`` of job ids + a fixed pool of daemon threads
  (``MAX_CONCURRENT_DOWNLOADS`` env, default 2, clamped 1-8). Extra jobs
  wait in the queue with status ``queued``.
* The same job id can never run twice at once: enqueue de-duplicates
  queued/running ids, and refuses jobs already ``downloading`` /
  ``processing`` / ``completed``.
* A daemon cleanup thread periodically deletes expired job folders
  (``downloads/{job_id}/``) and marks those jobs ``expired``.

Job-store contract assumed (see downloader.py): ``app.jobs.get_job(id)``
and ``app.jobs.update_job(id, **fields)``; job may be a dict or an object.
Cleanup additionally uses ``list_jobs()`` / ``get_all_jobs()`` / ``all_jobs()``
or a ``JOBS`` dict *if* the store exposes one, and otherwise discovers jobs
by scanning the downloads folder and calling ``get_job`` per folder, so it
works with only the guaranteed contract.

Environment knobs (all optional):
    MAX_CONCURRENT_DOWNLOADS   worker threads (2)
    CLEANUP_INTERVAL_SECONDS   expiry sweep interval (3600)
    DOWNLOAD_DIR / FILE_EXPIRY_HOURS   see downloader.py
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

try:  # package import (app.worker) with a plain-module fallback
    from . import downloader
    from .downloader import (
        STATUS_COMPLETED,
        STATUS_DOWNLOADING,
        STATUS_EXPIRED,
        STATUS_FAILED,
        STATUS_PROCESSING,
        STATUS_QUEUED,
    )
except ImportError:  # pragma: no cover - running inside backend/app directly
    import downloader  # type: ignore
    from downloader import (  # type: ignore
        STATUS_COMPLETED,
        STATUS_DOWNLOADING,
        STATUS_EXPIRED,
        STATUS_FAILED,
        STATUS_PROCESSING,
        STATUS_QUEUED,
    )

logger = logging.getLogger(__name__)

_ACTIVE_STATUSES = {STATUS_QUEUED, STATUS_DOWNLOADING, STATUS_PROCESSING}
_DONE_STATUSES = {STATUS_COMPLETED, "done"}
_FAILED_STATUSES = {STATUS_FAILED, "error"}
_SENTINEL = None  # queue item telling a worker thread to exit


def _max_workers() -> int:
    try:
        value = int(os.environ.get("MAX_CONCURRENT_DOWNLOADS", "") or 2)
    except ValueError:
        value = 2
    return max(1, min(8, value))


def _cleanup_interval() -> float:
    try:
        value = float(os.environ.get("CLEANUP_INTERVAL_SECONDS", "") or 3600)
    except ValueError:
        value = 3600.0
    return max(60.0, value)


class JobWorker:
    """Queue + thread pool + expiry cleanup. One shared instance below."""

    def __init__(self) -> None:
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._lock = threading.Lock()
        self._active: set[str] = set()  # queued or running job ids
        self._threads: list[threading.Thread] = []
        self._cleanup_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._started = False
        self._generation = 0  # bumped on start/stop; stale threads exit

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._stop.clear()
            self._started = True
            self._generation += 1
            generation = self._generation
            for index in range(_max_workers()):
                thread = threading.Thread(
                    target=self._run,
                    args=(generation,),
                    name=f"download-worker-{index + 1}",
                    daemon=True,
                )
                thread.start()
                self._threads.append(thread)
            self._cleanup_thread = threading.Thread(
                target=self._cleanup_loop, args=(generation,),
                name="download-cleanup", daemon=True
            )
            self._cleanup_thread.start()
            logger.info(
                "Worker started: %s download thread(s), cleanup every %ss",
                len(self._threads), int(_cleanup_interval()),
            )

    def stop(self, timeout: float = 5.0) -> None:
        """Signal threads to exit after their current job. Restartable."""
        with self._lock:
            if not self._started:
                return
            self._started = False
            self._generation += 1  # running threads exit after current job
            self._stop.set()
            threads, self._threads = self._threads, []
            cleanup, self._cleanup_thread = self._cleanup_thread, None
        deadline = time.monotonic() + timeout
        for thread in [*threads, cleanup]:
            if thread is not None:
                thread.join(max(0.0, deadline - time.monotonic()))

    @property
    def running(self) -> bool:
        return self._started

    def queue_size(self) -> int:
        return self._queue.qsize()

    def active_job_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._active)

    # -- enqueue -----------------------------------------------------------
    def enqueue(self, job_or_id: Any) -> bool:
        """Queue a job id, Job object or job dict. False if dup/already done."""
        if isinstance(job_or_id, (str, int)):
            job_id = str(job_or_id).strip()
            job = None
        else:
            job = job_or_id
            job_id = downloader.register_job(job) or ""
        if not job_id:
            return False

        if job is None:
            try:
                job = downloader.fetch_job(job_id)
            except Exception:
                logger.exception("enqueue: get_job failed for %s", job_id)
        if job is not None:
            status = str(downloader.get_field(job, "status") or "").lower()
            if status in {STATUS_DOWNLOADING, STATUS_PROCESSING,
                          *_DONE_STATUSES, "cancelled"}:
                logger.info("enqueue: job %s already %s, skipping",
                            job_id, status)
                return False
            # queued / failed / error / expired / unknown -> (re)queue it.

        with self._lock:
            if job_id in self._active:
                return False
            self._active.add(job_id)

        self.start()  # auto-start so main only has to call enqueue()
        downloader.update_job(
            job_id, status=STATUS_QUEUED, progress=0.0, error=None
        )
        self._queue.put(job_id)
        logger.info("Job %s queued (queue size %s)", job_id, self._queue.qsize())
        return True

    # -- worker loop -------------------------------------------------------
    def _run(self, generation: int) -> None:
        while generation == self._generation and not self._stop.is_set():
            try:
                job_id = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                if generation != self._generation:
                    # Pool was stopped/restarted while we waited: hand the
                    # job back for the new pool and exit.
                    if job_id is not _SENTINEL:
                        self._queue.put(job_id)
                    return
                logger.info("Job %s started", job_id)
                try:
                    downloader.download_job(job_id)
                except Exception as exc:  # download_job handles its own
                    logger.exception("Job %s crashed in worker", job_id)
                    downloader.update_job(
                        job_id,
                        status=STATUS_FAILED,
                        error=downloader.friendly_error(exc),
                    )
            finally:
                if job_id is not _SENTINEL and generation == self._generation:
                    with self._lock:
                        self._active.discard(job_id)
                self._queue.task_done()

    # -- expiry cleanup ----------------------------------------------------
    def _cleanup_loop(self, generation: int) -> None:
        # First sweep shortly after startup, then on the interval.
        if self._stop.wait(10.0) or generation != self._generation:
            return
        while generation == self._generation and not self._stop.is_set():
            try:
                removed = cleanup_expired_jobs(active_ids=self.active_job_ids())
                if removed:
                    logger.info("Cleanup removed %s expired job(s)", removed)
            except Exception:
                logger.exception("Expiry cleanup failed")
            if self._stop.wait(_cleanup_interval()):
                return
            if generation != self._generation:
                return


# Shared singleton + module-level convenience API ------------------------------
_worker = JobWorker()


def start_worker() -> None:
    _worker.start()


def stop_worker(timeout: float = 5.0) -> None:
    _worker.stop(timeout=timeout)


def enqueue(job_or_id: Any) -> bool:
    """Accepts a job id (str) or a Job object/dict (API contract)."""
    return _worker.enqueue(job_or_id)


def queue_size() -> int:
    return _worker.queue_size()


def is_running() -> bool:
    return _worker.running


# --- expiry cleanup (also callable directly, e.g. from a cron/admin route) ---
def _known_jobs() -> dict[str, Any]:
    """Best-effort {job_id: job} from the store, if it can list jobs."""
    try:
        jobs_module = downloader._jobs_module()
    except Exception:
        return {}
    for name in ("list_jobs", "get_all_jobs", "all_jobs"):
        fn = getattr(jobs_module, name, None)
        if callable(fn):
            try:
                result = fn()
            except Exception:
                logger.exception("jobs.%s() failed during cleanup", name)
                continue
            return _index_jobs(result)
    store = getattr(jobs_module, "store", None)
    list_fn = getattr(store, "list", None)
    if callable(list_fn):
        try:
            return _index_jobs(list_fn(limit=100000, offset=0))
        except TypeError:
            try:
                return _index_jobs(list_fn())
            except Exception:
                logger.exception("store.list() failed during cleanup")
        except Exception:
            logger.exception("store.list() failed during cleanup")
    jobs_dict = getattr(jobs_module, "JOBS", None)
    if isinstance(jobs_dict, dict):
        return {str(k): v for k, v in jobs_dict.items()}
    return {}


def _index_jobs(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return {str(k): v for k, v in result.items()}
    indexed: dict[str, Any] = {}
    if isinstance(result, Iterable):
        for job in result:
            job_id = downloader.get_field(job, "id")
            if job_id is not None:
                indexed[str(job_id)] = job
    return indexed


def _is_expired(job: Any, folder: Optional[Path], now: float) -> bool:
    expires_at = downloader.parse_time(downloader.get_field(job, "expires_at"))
    if expires_at is not None:
        return expires_at <= now
    # No expiry recorded: fall back to folder age vs retention window.
    retention = downloader.retention_seconds()
    if retention <= 0:
        return False
    if folder is not None and folder.exists():
        return folder.stat().st_mtime + retention <= now
    created_at = downloader.parse_time(downloader.get_field(job, "created_at"))
    return created_at is not None and created_at + retention <= now


def cleanup_expired_jobs(
    now: Optional[float] = None,
    active_ids: Optional[Iterable[str]] = None,
) -> int:
    """Delete expired ``downloads/{job_id}/`` folders; mark jobs expired.

    Returns how many job folders were removed. Jobs that are queued or
    downloading are never touched. Orphan folders (no matching job row)
    older than the retention window are removed too.
    """
    now = time.time() if now is None else now
    active = {str(i) for i in (active_ids or _worker.active_job_ids())}
    root = downloader.download_root()
    known = _known_jobs()
    removed = 0

    folders: dict[str, Path] = {}
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir():
                folders[child.name] = child

    # Union of store-known jobs and on-disk folders.
    for job_id in sorted(set(known) | set(folders)):
        if job_id in active:
            continue
        folder = folders.get(downloader.safe_job_dir_name(job_id)) \
            if _safe(job_id) else None
        job = known.get(job_id)
        if job is None and folder is not None:
            try:
                job = downloader.fetch_job(job_id)
            except Exception:
                logger.exception("cleanup: get_job failed for %s", job_id)

        status = str(downloader.get_field(job, "status") or "").lower()
        if status in _ACTIVE_STATUSES:
            continue

        if job is None:
            # Orphan folder: remove only once it is older than retention.
            retention = downloader.retention_seconds()
            if folder is None or retention <= 0:
                continue
            if folder.stat().st_mtime + retention > now:
                continue
        elif not _is_expired(job, folder, now):
            continue

        if folder is not None and _delete_job_folder(root, folder):
            removed += 1
        if job is not None and status not in {
            STATUS_EXPIRED, *_FAILED_STATUSES, "cancelled"
        }:
            downloader.update_job(
                job_id,
                status=STATUS_EXPIRED,
                filepath=None,
                filesize=0,
            )
    return removed


def _safe(job_id: str) -> bool:
    try:
        downloader.safe_job_dir_name(job_id)
        return True
    except Exception:
        return False


def _delete_job_folder(root: Path, folder: Path) -> bool:
    """Remove one job folder, refusing anything outside the download root."""
    try:
        resolved_root = root.resolve()
        resolved = folder.resolve()
        if resolved.parent != resolved_root:
            logger.warning("Cleanup refused path outside download root: %s",
                           resolved)
            return False
        shutil.rmtree(resolved)
        logger.info("Cleanup deleted expired folder %s", resolved)
        return True
    except FileNotFoundError:
        return False
    except Exception:
        logger.exception("Cleanup could not delete %s", folder)
        return False
