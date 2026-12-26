/*
 * Its2Pawan Downloader — frontend configuration.
 *
 * apiBase: base URL of the downloader API.
 *   Default "/api" means same-origin: the page calls
 *     POST   /api/info
 *     POST   /api/jobs
 *     GET    /api/jobs/{id}
 *     GET    /api/jobs/{id}/file
 *     DELETE /api/jobs/{id}
 *   To use a backend on another origin, set this to that origin's API
 *   base including the /api suffix, for example:
 *     apiBase: "https://api.example.com/api"
 *
 * Users can also override this at runtime from the Settings panel in the
 * page; that override is stored in localStorage and wins over this file.
 */
window.APP_CONFIG = {
  apiBase: "/api",
  pollIntervalMs: 1500,
  requestTimeoutMs: 45000
};
