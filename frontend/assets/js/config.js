/*
 * Its2Pawan Downloader — frontend configuration.
 *
 * The page always calls the built-in same-origin API:
 *     POST   /api/info
 *     POST   /api/jobs
 *     GET    /api/jobs/{id}
 *     GET    /api/jobs/{id}/file
 *     DELETE /api/jobs/{id}
 * There is no in-page API settings panel. To self-host, install the
 * backend first (VPS or Windows — see /api/docs), then point this
 * deployment's /api proxy (vercel.json rewrite) at that backend.
 */
window.APP_CONFIG = {
  pollIntervalMs: 1500,
  requestTimeoutMs: 45000
};
