/**
 * Media Explorer Downloader — frontend runtime config (EXAMPLE / reference)
 *
 * The live config the page actually loads is assets/js/config.js
 * (see the <script src="assets/js/config.js"> tag in index.html).
 *
 * By default the frontend calls the built-in same-origin /api.
 * Users with their own backend can add its API base URL from the
 * small settings (gear) button's personal menu; it is saved only in
 * their browser and Reset returns to the built-in /api.
 *
 * Before using the API, install the backend first:
 *   - VPS/Linux: one-line curl installer (see /api/docs)
 *   - Windows: Python 3.11+ + ffmpeg, pip install -r
 *     requirements-backend.txt, then python backend.py
 * Then add its API URL (ending in /api) in the settings menu, or
 * point this deployment's /api proxy (../vercel.json rewrite) at
 * that backend, for example http://YOUR-VPS-IP:8000/api/:path*
 */
window.APP_CONFIG = {
  pollIntervalMs: 1500,
  requestTimeoutMs: 45000
};
