/*
 * Media Explorer Downloader — frontend configuration.
 *
 * By default the page calls the built-in same-origin API:
 *     POST   /api/info
 *     POST   /api/jobs
 *     GET    /api/jobs/{id}
 *     GET    /api/jobs/{id}/file
 *     DELETE /api/jobs/{id}
 * Normal users change nothing. A user running their own backend can
 * tap the small settings (gear) button, open the personal menu and
 * save their own API base URL there (browser localStorage only,
 * health-checked before saving; Reset returns to built-in /api).
 * To self-host, install the backend first (VPS or Windows — see
 * /api/docs), then either add its API URL in that menu or point this
 * deployment's /api proxy (vercel.json rewrite) at that backend.
 */
window.APP_CONFIG = {
  pollIntervalMs: 1500,
  requestTimeoutMs: 45000
};
