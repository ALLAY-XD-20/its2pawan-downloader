# Media Explorer Downloader — Backend API Contract

Base URL (dev): `http://localhost:8000` · All bodies JSON · Errors: `{"detail": "message"}`

Run: `cd backend && pip install -r requirements.txt && uvicorn app.main:app --port 8000`

## Endpoints

### `GET /api/health`
`200 {"status":"ok","version":"1.0.0","yt_dlp_available":bool,"worker_available":bool,"jobs":int,"time":iso8601}`
Not rate-limited. `worker_available:false` means `app/queue.py` is missing and jobs stay `queued`.

### `POST /api/info`
Request: `{"url": "https://www.youtube.com/watch?v=..."}`
Response `200`:
```json
{"id":"...","title":"...","uploader":"...","thumbnail":"https://...",
 "duration":212,"view_count":12345,"webpage_url":"https://...","extractor":"Youtube",
 "formats":[{"format_id":"137","ext":"mp4","resolution":"1920x1080","width":1920,
   "height":1080,"fps":30,"vcodec":"avc1...","acodec":"none","filesize":123456,
   "format_note":"1080p","tbr":2500.0}]}
```
Direct stream URLs are never returned. Errors: `422` unsupported/invalid/too-long link or
extraction failure, `429` rate limit, `503` yt-dlp missing.

### `POST /api/jobs` → `202` (job object below)
Request: `{"url":"...","quality":"best|1080p|720p|480p|360p|audio","format_id":"137"}` —
`quality` defaults to `best`; `format_id` optional (from `/api/info`) and wins over `quality`.

### `GET /api/jobs?limit=50&offset=0&status=done`
`200 {"jobs":[job,...],"total":int}` — newest first. `limit` 1–200.

### `GET /api/jobs/{id}` → `200` job · `404` unknown id. Poll this for progress.

### `GET /api/jobs/{id}/file`
`200` file download (attachment, original filename). `409` if not `done`, `404` unknown/expired.

### `DELETE /api/jobs/{id}` → `204`
Deletes the record and its file. If the job is `downloading`/`processing` it is first marked
`cancelled`, then removed — the worker must check for this and stop (see worker contract).

## Job object
```json
{"id":"hex32","url":"...","quality":"best","format_id":null,
 "status":"queued|downloading|processing|done|error|cancelled","progress":0.0,
 "title":null,"thumbnail":null,"duration":null,"ext":null,"file_name":null,
 "file_size":null,"error":null,"download_url":null,
 "created_at":"iso8601","updated_at":"iso8601"}
```
`progress` is 0–100. `download_url` is `/api/jobs/{id}/file` only when `status="done"`.
The server-side `file_path` is never exposed.

## URL rules (app/security.py)
- Allowlist only (subdomains included): youtube.com, youtu.be, instagram.com, facebook.com,
  fb.watch, tiktok.com, x.com, twitter.com, vimeo.com, dailymotion.com, twitch.tv, reddit.com
- http/https only, ports 80/443 only, no embedded credentials
- localhost / `*.local` / private, loopback, link-local, reserved IP literals blocked (SSRF guard)
- Playlists: first entry only. No DRM circumvention, no login automation, no cookie
  extraction. Only download content you have the right to download.

## Environment variables (app/config.py)
| Var | Default | Meaning |
|---|---|---|
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000` | comma-separated allowed origins |
| `MAX_DURATION_SECONDS` | `7200` | reject longer media |
| `MAX_FILE_SIZE_MB` | `500` | worker must abort downloads above this |
| `RATE_LIMIT_REQUESTS` | `30` | per-IP requests per window (`/api/*`, health excluded) |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | rate-limit window |
| `DOWNLOAD_DIR` | `backend/downloads` | finished files (relative = against `backend/`) |
| `YTDLP_COOKIES_FILE` | _(unset)_ | optional path to operator-owned Netscape cookies file; passed to yt-dlp only if the file exists. Never accepted via API. |

## Worker contract (for `app/queue.py` — Minion 3)
`main.py` does `from . import queue` in a try/except and calls **`queue.enqueue(job)`**
right after creating a job. If the module/function is absent, jobs stay `queued`.

`enqueue(job: app.jobs.Job) -> None` must:
1. Return quickly (run the download in a thread/task; do not block the request).
2. Use the shared store: `from .jobs import store` — mutate the passed `Job` in place and
   call `job.touch()` after changes. Statuses: `queued → downloading → processing → done`,
   or `error` with a user-safe `job.error` string. Update `progress` (0–100), and fill
   `title`, `thumbnail`, `duration`, `ext` when known.
3. Before/while downloading, re-check `store.get(job.id)`: if `None` or
   `job.status == "cancelled"`, abort and delete any partial file.
4. Re-validate with `security.validate_url(job.url)`; enforce `MAX_DURATION_SECONDS` and
   `MAX_FILE_SIZE_MB` from `app.config.settings` (abort + `error` if exceeded).
5. Format choice: `job.format_id` if set, else map `job.quality`
   (`best` → best video+audio, `1080p`…`360p` → height cap, `audio` → best audio).
6. Save the finished file inside `settings.download_dir`, then set `job.file_path`
   (absolute), `job.file_name`, `job.file_size`, `progress=100`, `status="done"`.
   The API refuses to serve files outside `DOWNLOAD_DIR`.
7. Same yt-dlp rules as the API: no DRM/login bypass; `YTDLP_COOKIES_FILE` env only.
