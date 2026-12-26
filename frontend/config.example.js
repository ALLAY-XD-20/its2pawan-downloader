/**
 * Its2Pawan Downloader — frontend runtime config (EXAMPLE / reference)
 *
 * The live config the page actually loads is assets/js/config.js
 * (see the <script src="assets/js/config.js"> tag in index.html).
 * This example mirrors that file's exact shape — copy the values you
 * need into assets/js/config.js:
 *     cp frontend/config.example.js frontend/assets/js/config.js
 *
 * ===========================================================================
 * DEPLOY TRUTH — read before deploying
 * ===========================================================================
 * yt-dlp is NOT reliable on Vercel serverless: short function timeouts,
 * an ephemeral read-only filesystem, no persistent downloads volume, and
 * no ffmpeg by default. Long downloads and audio/video merges will fail.
 *
 * Correct split:
 *   - Frontend (this static folder) -> Vercel   (see ../vercel.json)
 *   - Backend  (Dockerfile at repo root) -> VPS / Render / Railway / Fly.io
 *
 * Then connect them ONE of these two ways (apiBase INCLUDES the /api
 * suffix, matching the backend routes /api/info, /api/jobs, ...):
 *
 *   Option A — direct API URL:
 *     apiBase: "https://api.your-domain.com/api"
 *     and add your Vercel domain to the backend's CORS_ORIGINS env var.
 *
 *   Option B — same-origin proxy (no CORS):
 *     apiBase: "/api"  (the default)
 *     and replace YOUR-BACKEND.example.com in ../vercel.json rewrites
 *     with your real backend host, so Vercel proxies /api/* to it.
 *     Note: proxied responses pass through Vercel, so very large file
 *     downloads are better served via Option A direct links.
 *
 * Users can also override apiBase at runtime from the Settings panel;
 * that override is stored in localStorage and wins over this file.
 * ===========================================================================
 */
window.APP_CONFIG = {
  // "/api" = same-origin (local dev behind one server, or Option B proxy).
  // Local split dev (frontend on :5500, backend on :8000):
  //   apiBase: "http://localhost:8000/api"
  apiBase: "/api",
  pollIntervalMs: 1500,
  requestTimeoutMs: 45000
};
