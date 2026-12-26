/**
 * Media Explorer Downloader — frontend runtime config (EXAMPLE / reference)
 *
 * The live config the page actually loads is assets/js/config.js
 * (see the <script src="assets/js/config.js"> tag in index.html).
 *
 * The frontend always calls the built-in same-origin /api. There is
 * no in-page API settings panel and no per-user API URL.
 *
 * Before using the API, install the backend first:
 *   - VPS/Linux: one-line curl installer (see /api/docs)
 *   - Windows: Python 3.11+ + ffmpeg, pip install -r
 *     requirements-backend.txt, then python backend.py
 * Then point this deployment's /api proxy (../vercel.json rewrite)
 * at that backend, for example http://YOUR-VPS-IP:8000/api/:path*
 */
window.APP_CONFIG = {
  pollIntervalMs: 1500,
  requestTimeoutMs: 45000
};
