/*
 * Media Explorer Downloader — frontend logic.
 *
 * API contract (default built-in same-origin base "/api",
 * or the user's own API base saved from the settings menu):
 *   POST   {base}/info        { url }                    -> { title, thumbnail, duration, platform, formats: [{ height, label }] }
 *   POST   {base}/jobs        { url, quality, format }   -> job { id, status, progress, filename, filesize, error }
 *                               quality: "720" | "mp3-192"   format: "mp4" | "mp3"
 *   GET    {base}/jobs/{id}                              -> job (status: queued | downloading | processing | done | error)
 *   GET    {base}/jobs/{id}/file                         -> the finished file
 *   DELETE {base}/jobs/{id}                              -> removes the job
 *   GET    {base}/health                                 -> { status, mode?, vercel_lite? }
 *   GET    {base}/download?url=..&quality=720|mp3-192    -> direct file (vercel-lite mode only)
 *
 * Default is the built-in "/api"; the small settings button opens a
 * personal menu where a user can save their own API base URL
 * (localStorage only, health-checked before saving).
 */
(function () {
  "use strict";

  /* ---------------- constants ---------------- */

  var LS_HISTORY = "its2pawan_downloader_history";
  var LS_JOBS = "its2pawan_downloader_jobs";
  var LS_API_BASE = "media_explorer_api_base";
  var LS_SERVER_MODE = "media_explorer_server_mode";
  var BUILTIN_API_BASE = "/api";       // System Core (Vercel -> VPS proxy)
  var LITE_API_BASE = "/api/lite";     // Vercel serverless lite functions
  var SERVER_MODES = { full: BUILTIN_API_BASE, lite: LITE_API_BASE };
  var HISTORY_LIMIT = 30;

  var VIDEO_QUALITIES = [
    { height: 144, tag: "Low" },
    { height: 240, tag: "SD" },
    { height: 360, tag: "SD" },
    { height: 480, tag: "SD+" },
    { height: 720, tag: "HD" },
    { height: 1080, tag: "Full HD" }
  ];
  var AUDIO_QUALITIES = [
    { kbps: 128, tag: "Small file" },
    { kbps: 192, tag: "Balanced" },
    { kbps: 320, tag: "Best audio" }
  ];

  var STATUS_LABELS = {
    queued: "Queued",
    downloading: "Downloading",
    processing: "Processing",
    done: "Done",
    error: "Failed",
    direct: "Direct download"
  };

  /* Inline SVG platform marks (simplified, drawn for this UI). */
  function svgIcon(inner, filled) {
    var attrs = filled
      ? 'fill="currentColor"'
      : 'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"';
    return '<svg viewBox="0 0 24 24" ' + attrs + ' aria-hidden="true">' + inner + "</svg>";
  }

  var ICONS = {
    link: svgIcon('<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>'),
    play: svgIcon('<rect x="2" y="5" width="20" height="14" rx="3"/><path d="m10 9.5 5 2.5-5 2.5z" fill="currentColor" stroke="none"/>'),
    check: svgIcon('<path d="M20 6 9 17l-5-5"/>'),
    alert: svgIcon('<circle cx="12" cy="12" r="9"/><path d="M12 8v5"/><path d="M12 16.5h.01"/>'),
    info: svgIcon('<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 7.5h.01"/>'),
    download: svgIcon('<path d="M12 3v11"/><path d="m7 10 5 5 5-5"/><path d="M4 19h16"/>'),
    trash: svgIcon('<path d="M4 7h16"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/><path d="M6 7l1 13a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1l1-13"/><path d="M10 11v6M14 11v6"/>'),
    retry: svgIcon('<path d="M21 12a9 9 0 1 1-2.6-6.4L21 8"/><path d="M21 3v5h-5"/>'),
    reuse: svgIcon('<path d="M5 12h14"/><path d="m13 6 6 6-6 6"/>')
  };

  var PLATFORMS = [
    {
      id: "youtube", name: "YouTube", tagline: "Videos & Shorts",
      hosts: ["youtube.com", "youtu.be", "youtube-nocookie.com", "music.youtube.com"],
      icon: svgIcon('<rect x="2.5" y="5.5" width="19" height="13" rx="4"/><path d="m10.2 9.3 4.8 2.7-4.8 2.7z" fill="currentColor" stroke="none"/>')
    },
    {
      id: "instagram", name: "Instagram", tagline: "Reels & posts",
      hosts: ["instagram.com", "instagr.am"],
      icon: svgIcon('<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><path d="M17.2 6.8h.01"/>')
    },
    {
      id: "tiktok", name: "TikTok", tagline: "Short videos",
      hosts: ["tiktok.com", "vm.tiktok.com", "vt.tiktok.com"],
      icon: svgIcon('<path d="M9 18.5a3.5 3.5 0 1 1-3.5-3.5c.3 0 .7 0 1 .1"/><path d="M9 18.5V5l10-2v11.5"/><circle cx="15.5" cy="14.5" r="3.5"/>')
    },
    {
      id: "x", name: "X (Twitter)", tagline: "Posts & clips",
      hosts: ["x.com", "twitter.com", "mobile.twitter.com"],
      icon: svgIcon('<path d="M4 4l16 16M20 4L4 20" stroke-width="2.8"/>')
    },
    {
      id: "facebook", name: "Facebook", tagline: "Videos & Reels",
      hosts: ["facebook.com", "fb.watch", "fb.com", "m.facebook.com"],
      icon: svgIcon('<path d="M14.5 8.5H17V4.5h-2.5C12 4.5 10 6.5 10 9v2.5H7.5v4H10V21h4.5v-5.5h2.6l.9-4h-3.5V9c0-.3.2-.5.5-.5z"/>', true)
    },
    {
      id: "vimeo", name: "Vimeo", tagline: "Creator videos",
      hosts: ["vimeo.com", "player.vimeo.com"],
      icon: svgIcon('<path d="M4 5l6 14h3L19 5h-3.4L11.6 15 8.2 5z"/>', true)
    },
    {
      id: "twitch", name: "Twitch", tagline: "Clips & VODs",
      hosts: ["twitch.tv", "clips.twitch.tv"],
      icon: svgIcon('<path d="M5 3h16v11l-4.5 4.5H12L9.5 21H6v-2.5H4z"/><path d="M10 8v5M15.5 8v5"/>')
    },
    {
      id: "soundcloud", name: "SoundCloud", tagline: "Audio tracks",
      hosts: ["soundcloud.com", "on.soundcloud.com"],
      icon: svgIcon('<path d="M3 15v-3M6.5 17V9M10 18V7"/><path d="M13 18h5.5a3.5 3.5 0 0 0 .6-6.9A5.5 5.5 0 0 0 13 9.6z"/>')
    },
    {
      id: "reddit", name: "Reddit", tagline: "Posts & videos",
      hosts: ["reddit.com", "redd.it", "old.reddit.com"],
      icon: svgIcon('<circle cx="12" cy="13.5" r="7"/><circle cx="9" cy="13" r="1" fill="currentColor" stroke="none"/><circle cx="15" cy="13" r="1" fill="currentColor" stroke="none"/><path d="M9 16.5c.9.8 5.1.8 6 0"/><path d="M12 6.5 14 3.5l3 .8"/><circle cx="17.8" cy="4.4" r="1.4"/>')
    },
    {
      id: "generic", name: "Direct link", tagline: "MP4 / media URL",
      hosts: [],
      icon: svgIcon('<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>')
    }
  ];

  /* ---------------- dom ---------------- */

  function $(id) { return document.getElementById(id); }

  var els = {
    backendStatus: $("backendStatus"),
    backendStatusText: $("backendStatusText"),
    fetchForm: $("fetchForm"),
    urlInput: $("urlInput"),
    urlField: document.querySelector(".url-field"),
    platformIcon: $("platformIcon"),
    platformHint: $("platformHint"),
    urlError: $("urlError"),
    clearUrlBtn: $("clearUrlBtn"),
    pasteBtn: $("pasteBtn"),
    fetchBtn: $("fetchBtn"),
    infoSkeleton: $("infoSkeleton"),
    infoEmpty: $("infoEmpty"),
    mediaPanel: $("mediaPanel"),
    mediaThumb: $("mediaThumb"),
    thumbFallback: $("thumbFallback"),
    mediaDuration: $("mediaDuration"),
    mediaPlatform: $("mediaPlatform"),
    mediaTitle: $("mediaTitle"),
    mediaUrl: $("mediaUrl"),
    factDuration: $("factDuration"),
    factFormats: $("factFormats"),
    factSelected: $("factSelected"),
    videoChips: $("videoChips"),
    audioChips: $("audioChips"),
    qualityNote: $("qualityNote"),
    addQueueBtn: $("addQueueBtn"),
    addQueueLabel: $("addQueueLabel"),
    fetchAnotherBtn: $("fetchAnotherBtn"),
    jobList: $("jobList"),
    queueEmpty: $("queueEmpty"),
    queueCount: $("queueCount"),
    navQueueBadge: $("navQueueBadge"),
    historyList: $("historyList"),
    historyEmpty: $("historyEmpty"),
    clearHistoryBtn: $("clearHistoryBtn"),
    platformGrid: $("platformGrid"),
    toastStack: $("toastStack"),
    settingsBtn: $("settingsBtn"),
    personalMenu: $("personalMenu"),
    personalMenuClose: $("personalMenuClose"),
    personalApiForm: $("personalApiForm"),
    personalApiInput: $("personalApiInput"),
    personalApiSave: $("personalApiSave"),
    personalApiReset: $("personalApiReset"),
    personalApiCurrent: $("personalApiCurrent"),
    personalApiError: $("personalApiError"),
    serverModeHint: $("serverModeHint"),
    modeBtns: Array.prototype.slice.call(document.querySelectorAll("[data-server-mode]"))
  };

  /* ---------------- state ---------------- */

  var state = {
    currentUrl: "",
    currentInfo: null,
    selected: { quality: "720", format: "mp4", label: "720p MP4" },
    availableHeights: null, // null = unknown, all enabled
    jobs: new Map(),        // id -> entry
    backend: { status: "checking", vercelLite: false, canDownload: false, checkedOnce: false, healthSeq: 0 },
    history: loadJson(LS_HISTORY, [])
  };

  /* ---------------- small helpers ---------------- */

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function loadJson(key, fallback) {
    try {
      var raw = window.localStorage.getItem(key);
      if (!raw) return fallback;
      var parsed = JSON.parse(raw);
      return parsed == null ? fallback : parsed;
    } catch (err) {
      return fallback;
    }
  }

  function saveJson(key, value) {
    try { window.localStorage.setItem(key, JSON.stringify(value)); } catch (err) { /* storage full/blocked: non-fatal */ }
  }

  function safeMediaUrl(url) {
    if (!url || typeof url !== "string") return "";
    try {
      var parsed = new URL(url, window.location.href);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") return parsed.href;
    } catch (err) { /* fall through */ }
    return "";
  }

  function formatDuration(duration) {
    if (duration == null || duration === "") return "";
    if (typeof duration === "string" && /^\d{1,2}(:\d{2}){1,2}$/.test(duration.trim())) return duration.trim();
    var seconds = Number(duration);
    if (!isFinite(seconds) || seconds <= 0) return typeof duration === "string" ? duration : "";
    seconds = Math.round(seconds);
    var h = Math.floor(seconds / 3600);
    var m = Math.floor((seconds % 3600) / 60);
    var s = seconds % 60;
    var mm = h > 0 && m < 10 ? "0" + m : String(m);
    var ss = s < 10 ? "0" + s : String(s);
    return h > 0 ? h + ":" + mm + ":" + ss : mm + ":" + ss;
  }

  function formatBytes(bytes) {
    if (bytes == null || bytes === "") return "";
    if (typeof bytes === "string" && /[a-zA-Z]/.test(bytes)) return bytes;
    var n = Number(bytes);
    if (!isFinite(n) || n <= 0) return "";
    var units = ["B", "KB", "MB", "GB"];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
    return (i === 0 ? String(Math.round(n)) : n.toFixed(n >= 100 ? 0 : 1)) + " " + units[i];
  }

  function formatDateTime(timestamp) {
    try {
      return new Date(timestamp).toLocaleString(undefined, {
        day: "numeric", month: "short", hour: "numeric", minute: "2-digit"
      });
    } catch (err) {
      return "";
    }
  }

  function clampProgress(value) {
    var n = Number(value);
    if (!isFinite(n)) return 0;
    return Math.max(0, Math.min(100, Math.round(n)));
  }

  /* ---------------- toasts ---------------- */

  function toast(message, type) {
    type = type || "info";
    var icons = { success: ICONS.check, error: ICONS.alert, info: ICONS.info };
    var node = document.createElement("div");
    node.className = "toast toast-" + type;
    node.setAttribute("role", type === "error" ? "alert" : "status");
    node.innerHTML = '<span class="toast-icon">' + (icons[type] || icons.info) + "</span><span>" + escapeHtml(message) + "</span>";
    els.toastStack.appendChild(node);
    window.setTimeout(function () {
      node.classList.add("is-leaving");
      window.setTimeout(function () { node.remove(); }, 320);
    }, 4200);
  }

  /* ---------------- api config ---------------- */

  // Default: built-in same-origin /api. A user who runs their own
  // backend can save its API base URL from the personal settings menu;
  // it lives only in this browser's localStorage.
  function normalizeApiBase(value) {
    var text = typeof value === "string" ? value.trim() : "";
    if (!text) return { error: "API URL likho, ya built-in API ke liye Reset dabao." };
    var parsed;
    try { parsed = new URL(text); } catch (err) {
      return { error: "Ye sahi URL nahi lag raha. Example: https://api.example.com/api" };
    }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return { error: "Sirf http:// ya https:// wala API URL chalega." };
    }
    if (parsed.username || parsed.password || parsed.search || parsed.hash) {
      return { error: "URL me username, password ya ?query mat rakho — sirf API base URL do." };
    }
    var path = parsed.pathname.replace(/\/+$/, "");
    if (!/\/api$/.test(path)) {
      return { error: "URL ke end me /api zarur rakho, jaise https://api.example.com/api" };
    }
    var local = /^(localhost|127\.0\.0\.1|\[::1\])$/i.test(parsed.hostname);
    if (window.location.protocol === "https:" && parsed.protocol === "http:" && !local) {
      return { error: "Ye site HTTPS hai, isliye http:// wala API browser block kar dega. Apne API par HTTPS lagao, ya apne PC ke liye http://127.0.0.1:8000/api use karo." };
    }
    return { base: parsed.origin + path };
  }

  function loadCustomApiBase() {
    try {
      var raw = window.localStorage.getItem(LS_API_BASE);
      if (!raw) return "";
      var result = normalizeApiBase(raw);
      return result.base || "";
    } catch (err) {
      return "";
    }
  }

  function loadServerMode(customBase) {
    try {
      var saved = window.localStorage.getItem(LS_SERVER_MODE);
      if (saved === "full" || saved === "lite" || saved === "custom") {
        if (saved !== "custom" || customBase) return saved;
      }
    } catch (err) { /* fall through */ }
    // Backward compat: a previously saved custom API stays active.
    return customBase ? "custom" : "full";
  }

  var CUSTOM_API_BASE = loadCustomApiBase();
  var SERVER_MODE = loadServerMode(CUSTOM_API_BASE);
  var API_BASE = SERVER_MODE === "custom" ? CUSTOM_API_BASE : SERVER_MODES[SERVER_MODE];

  function getApiBase() { return API_BASE; }
  function getServerMode() { return SERVER_MODE; }
  function isCustomApi() { return SERVER_MODE === "custom"; }
  function serverModeLabel() {
    return SERVER_MODE === "lite" ? "Lite"
      : SERVER_MODE === "custom" ? "Custom" : "System Core";
  }

  function updateModeButtons() {
    els.modeBtns.forEach(function (btn) {
      btn.setAttribute("aria-pressed",
        btn.getAttribute("data-server-mode") === SERVER_MODE ? "true" : "false");
    });
    if (els.serverModeHint) {
      els.serverModeHint.textContent =
        SERVER_MODE === "lite"
          ? "Lite server: direct download only, queue/merge/MP3 conversion nahi. Kuch sites Lite IP ko block kar sakti hain — tab System Core try karo."
          : SERVER_MODE === "custom"
            ? "Custom server: apna API use ho raha hai (" + CUSTOM_API_BASE + "). Badalne ke liye gear settings kholo."
            : "System Core server: queue, 1080p merge aur MP3 conversion. File 48 ghante baad auto delete.";
    }
  }

  function apiUrl(path) {
    return API_BASE + path;
  }

  // Health-check a candidate API base before saving it, so a wrong URL
  // never replaces a working one.
  function testApiBase(base) {
    var controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = controller
      ? window.setTimeout(function () { controller.abort(); }, 12000)
      : null;
    var init = { headers: { Accept: "application/json" }, cache: "no-store" };
    if (controller) init.signal = controller.signal;
    return fetch(base + "/health", init).then(function (response) {
      if (timer) window.clearTimeout(timer);
      return response.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (err) { data = null; }
        if (!response.ok || !data || typeof data !== "object") throw new Error("unhealthy");
        if (data.status && !/^(ok|online|healthy)$/i.test(String(data.status))) {
          throw new Error("unhealthy");
        }
        return data;
      });
    }).catch(function (err) {
      if (timer) window.clearTimeout(timer);
      throw err;
    });
  }

  /* ---------------- personal settings menu ---------------- */

  var lastFocusedBeforeMenu = null;

  function personalApiStatusText() {
    var where = isCustomApi()
      ? "Abhi apna API use ho raha hai: " + API_BASE
      : "Abhi " + serverModeLabel() + " server (" + API_BASE + ") use ho raha hai.";
    var status = state.backend.status === "online"
      ? " Server online hai."
      : state.backend.status === "offline"
        ? " Server abhi offline dikh raha hai."
        : " Server check ho raha hai...";
    return where + status;
  }

  function updatePersonalMenu() {
    if (els.personalApiInput) {
      els.personalApiInput.value = CUSTOM_API_BASE || "";
    }
    if (els.personalApiCurrent) {
      els.personalApiCurrent.textContent = personalApiStatusText();
    }
    if (els.personalApiError) els.personalApiError.hidden = true;
  }

  function showPersonalApiError(message) {
    if (!els.personalApiError) return;
    els.personalApiError.textContent = message;
    els.personalApiError.hidden = false;
  }

  function openPersonalMenu() {
    if (!els.personalMenu) return;
    lastFocusedBeforeMenu = document.activeElement;
    updatePersonalMenu();
    els.personalMenu.hidden = false;
    document.body.classList.add("modal-open");
    if (els.personalApiInput) els.personalApiInput.focus();
  }

  function closePersonalMenu() {
    if (!els.personalMenu || els.personalMenu.hidden) return;
    els.personalMenu.hidden = true;
    document.body.classList.remove("modal-open");
    if (lastFocusedBeforeMenu && lastFocusedBeforeMenu.focus) {
      lastFocusedBeforeMenu.focus();
    } else if (els.settingsBtn) {
      els.settingsBtn.focus();
    }
  }

  function applyServerMode(mode, message) {
    var base = mode === "custom" ? CUSTOM_API_BASE : SERVER_MODES[mode];
    if (!base) { openPersonalMenu(); return; }
    if (base !== API_BASE) {
      // Job ids belong to the old server: stop polling them on the new
      // one and let Retry recreate them there. Done cards keep their
      // existing file link to the old server.
      settleRestoredJobs("Server badal gaya hai, isliye ye job ruk gaya. Retry dabao, naye server par dobara ban jayega.");
    }
    SERVER_MODE = mode;
    API_BASE = base;
    try { window.localStorage.setItem(LS_SERVER_MODE, mode); } catch (err) {}
    state.backend.checkedOnce = false;
    state.backend.vercelLite = mode === "lite";
    updateModeButtons();
    updatePersonalMenu();
    if (message) toast(message, "success");
    checkBackendHealth().then(updatePersonalMenu);
  }

  function onModeButtonClick(event) {
    var mode = event.currentTarget.getAttribute("data-server-mode");
    if (mode === SERVER_MODE) return;
    if (mode === "custom" && !CUSTOM_API_BASE) {
      toast("Pehle apna API add karo, phir Custom mode chalega.", "info");
      openPersonalMenu();
      return;
    }
    applyServerMode(mode, serverModeLabelFor(mode) + " server on ho gaya.");
  }

  function serverModeLabelFor(mode) {
    return mode === "lite" ? "Lite" : mode === "custom" ? "Custom" : "System Core";
  }

  function onPersonalApiSave(event) {
    event.preventDefault();
    var result = normalizeApiBase(els.personalApiInput ? els.personalApiInput.value : "");
    if (result.error) { showPersonalApiError(result.error); return; }
    if (els.personalApiError) els.personalApiError.hidden = true;
    if (els.personalApiSave) {
      els.personalApiSave.disabled = true;
      els.personalApiSave.classList.add("is-loading");
    }
    testApiBase(result.base).then(function () {
      CUSTOM_API_BASE = result.base;
      try { window.localStorage.setItem(LS_API_BASE, result.base); } catch (err) {}
      applyServerMode("custom", "Custom server save ho gaya: " + result.base);
    }).catch(function () {
      showPersonalApiError(
        "Is API se health check fail ho gaya. Backend chalu hai ya nahi, URL ke end me /api hai ya nahi, aur CORS me is site ka origin allowed hai ya nahi — ye check karo. Kuch save nahi hua; chaho to Reset to built-in dabakar built-in API par wapas aa jao."
      );
    }).then(function () {
      if (els.personalApiSave) {
        els.personalApiSave.disabled = false;
        els.personalApiSave.classList.remove("is-loading");
      }
    });
  }

  function onPersonalApiReset() {
    CUSTOM_API_BASE = "";
    try { window.localStorage.removeItem(LS_API_BASE); } catch (err) {}
    applyServerMode("full", "System Core server par wapas aa gaye.");
  }

  function onPersonalMenuKeydown(event) {
    if (!els.personalMenu || els.personalMenu.hidden) return;
    if (event.key === "Escape") { event.preventDefault(); closePersonalMenu(); return; }
    if (event.key !== "Tab") return;
    var focusable = els.personalMenu.querySelectorAll(
      'button:not([disabled]), input, a[href]'
    );
    if (!focusable.length) return;
    var first = focusable[0];
    var last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
  }

  /* ---------------- backend status ---------------- */

  var OFFLINE_MSG = "Download server offline hai. Thodi der baad phir try karo.";

  function setBackendStatus(status, vercelLite, canDownload) {
    state.backend.status = status;
    if (typeof vercelLite === "boolean") state.backend.vercelLite = vercelLite;
    state.backend.canDownload = !!canDownload;
    if (els.backendStatus) {
      var pillClass = status === "online" ? "status-done"
        : status === "offline" ? "status-error" : "status-queued";
      els.backendStatus.className = "backend-status status-pill " + pillClass;
    }
    if (els.backendStatusText) {
      els.backendStatusText.textContent =
        status === "checking" ? "Server check ho raha hai..."
        : status === "offline" ? "Download server offline hai"
        : "Download server online hai (" + serverModeLabel() + " mode)";
    }
    if (els.addQueueLabel) {
      els.addQueueLabel.textContent =
        status === "online" && state.backend.vercelLite ? "Direct download" : "Add to queue";
    }
  }

  function markBackendOffline() {
    setBackendStatus("offline", state.backend.vercelLite, false);
  }

  // Restored queue cards must not sit at fake "Queued 0%" when there is no
  // queue to run them (offline, or lite mode): say so plainly, keep Retry.
  function settleRestoredJobs(message) {
    state.jobs.forEach(function (entry) {
      if (entry.job.status === "done" || entry.job.status === "error") return;
      stopPolling(entry);
      entry.job = Object.assign({}, entry.job, { status: "error", error: message });
      updateJobCard(entry);
    });
    persistJobs();
  }

  function checkBackendHealth(attempt) {
    attempt = attempt || 0;
    // Only the latest check may update the pill: a slow System Core
    // response must never overwrite a Lite result (or vice versa),
    // which left the pill stuck on "Server check ho raha hai...".
    var seq = ++state.backend.healthSeq;
    var modeAtStart = SERVER_MODE;
    var firstCheck = !state.backend.checkedOnce;
    if (attempt === 0) setBackendStatus("checking", state.backend.vercelLite, false);
    var controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    // Lite is a cold-starting serverless function: give it a short
    // timeout and one retry instead of hanging on "checking".
    var timeoutMs = modeAtStart === "lite" ? 8000 : 15000;
    var timer = controller
      ? window.setTimeout(function () { controller.abort(); }, timeoutMs)
      : null;
    var init = { headers: { Accept: "application/json" }, cache: "no-store" };
    if (controller) init.signal = controller.signal;

    function isStale() { return seq !== state.backend.healthSeq; }

    // Timer stays armed until the body is parsed: clearing it when the
    // headers arrive let a stalled body hang the check forever.
    return fetch(apiUrl("/health"), init).then(function (response) {
      return response.text().then(function (text) {
        if (timer) window.clearTimeout(timer);
        var data = null;
        if (text) {
          try { data = JSON.parse(text); } catch (err) { data = null; }
        }
        if (!response.ok || !data || typeof data !== "object") throw new Error("unhealthy");
        if (data.status && !/^(ok|online|healthy)$/i.test(String(data.status))) {
          throw new Error("unhealthy");
        }
        return data;
      });
    }).then(function (data) {
      if (isStale()) return state.backend;
      var mode = typeof data.mode === "string" ? data.mode.toLowerCase() : "";
      var vercelLite =
        modeAtStart === "lite" ||
        mode === "vercel-lite" || mode === "vercel_lite" || mode === "lite" ||
        data.vercel_lite === true || data.vercelLite === true;
      state.backend.checkedOnce = true;
      if (data.worker_available === false && !vercelLite) {
        setBackendStatus("offline", false, false);
        if (firstCheck) settleRestoredJobs(OFFLINE_MSG);
      } else {
        setBackendStatus("online", vercelLite, true);
        if (firstCheck && vercelLite) {
          settleRestoredJobs("Lite mode me queue nahi chalta. Video dobara fetch karke Direct download use karo.");
        }
      }
      return state.backend;
    }).catch(function () {
      if (timer) window.clearTimeout(timer);
      if (isStale()) return state.backend;
      // One retry for a Lite cold start / transient abort before
      // declaring offline; the pill stays on "checking" meanwhile.
      if (modeAtStart === "lite" && attempt === 0) {
        return new Promise(function (resolve) {
          window.setTimeout(function () { resolve(checkBackendHealth(1)); }, 1200);
        });
      }
      state.backend.checkedOnce = true;
      markBackendOffline();
      if (firstCheck) settleRestoredJobs(OFFLINE_MSG);
      return state.backend;
    });
  }

  // Resolves true only when a download may really start. Re-checks health
  // once when the last known state was offline/checking, so a server that
  // came back works without a page reload.
  function ensureBackendForDownload() {
    if (state.backend.canDownload) return Promise.resolve(true);
    return checkBackendHealth().then(function (backend) { return backend.canDownload; });
  }

  /* ---------------- human error messages ---------------- */

  // Raw transport text ("Request failed (502)", "Bad Gateway", ...) is never
  // shown to the user. A real message from the API (platform block, login
  // chahiye, ...) is shown as-is.
  var RAW_ERROR_RE = /request failed|bad gateway|gateway time-?out|service unavailable|internal server error|^\s*\d{3}\b|\bhttp\s*\d{3}\b/i;

  function cleanErrorMessage(message, fallback) {
    var text = typeof message === "string" ? message.trim() : "";
    text = text.replace(/\s*\(\d{3}\)\s*$/, "");
    if (!text || RAW_ERROR_RE.test(text)) return fallback;
    return text;
  }

  function humanErrorForStatus(status) {
    if (status === 401 || status === 403) {
      return "Is content ke liye login ya permission chahiye, isliye ye download nahi ho sakta.";
    }
    if (status === 404) return "Ye link ya job server par nahi mila.";
    if (status === 429) return "Bahut zyada requests ho gayi hain. Thodi der ruk kar phir try karo.";
    if (status === 400 || status === 422) {
      return "Link check karo, server ne ye link accept nahi kiya.";
    }
    if (status === 502 || status === 503 || status === 504) return OFFLINE_MSG;
    return "Kuch gadbad ho gayi. Thodi der baad phir try karo.";
  }

  function extractApiMessage(data) {
    if (!data || typeof data !== "object") return "";
    var candidates = [data.message, data.error, data.detail];
    for (var i = 0; i < candidates.length; i += 1) {
      var candidate = candidates[i];
      if (typeof candidate === "string" && candidate.trim()) return candidate;
      if (Array.isArray(candidate) && candidate.length) {
        var first = candidate[0];
        if (typeof first === "string" && first.trim()) return first;
        if (first && typeof first.msg === "string") return first.msg;
        if (first && typeof first.message === "string") return first.message;
      }
      if (candidate && typeof candidate === "object") {
        if (typeof candidate.message === "string") return candidate.message;
        if (typeof candidate.msg === "string") return candidate.msg;
      }
    }
    return "";
  }

  /* ---------------- api calls ---------------- */

  function apiFetch(path, options) {
    options = options || {};
    var timeoutMs = (window.APP_CONFIG && window.APP_CONFIG.requestTimeoutMs) || 45000;
    var controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = controller
      ? window.setTimeout(function () { controller.abort(); }, timeoutMs)
      : null;

    var init = {
      method: options.method || "GET",
      headers: { Accept: "application/json" }
    };
    if (options.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    if (controller) init.signal = controller.signal;

    return fetch((options.base || API_BASE) + path, init).then(function (response) {
      if (timer) window.clearTimeout(timer);
      return response.text().then(function (text) {
        var data = null;
        if (text) {
          try { data = JSON.parse(text); } catch (err) { data = null; }
        }
        if (!response.ok) {
          // Show the API's own human message (message/error/detail) when it
          // sends one; never surface a raw status like "Request failed (502)".
          var error = new Error(
            cleanErrorMessage(extractApiMessage(data), humanErrorForStatus(response.status))
          );
          error.status = response.status;
          if (response.status === 502 || response.status === 504) markBackendOffline();
          throw error;
        }
        return data || {};
      });
    }).catch(function (err) {
      if (timer) window.clearTimeout(timer);
      if (err && err.name === "AbortError") {
        throw new Error("Server ne jawab dene me bahut der laga di. Thodi der baad phir try karo.");
      }
      if (err instanceof TypeError) {
        markBackendOffline();
        throw new Error(OFFLINE_MSG);
      }
      throw err;
    });
  }

  /* ---------------- platform detection ---------------- */

  function detectPlatform(rawUrl) {
    var value = String(rawUrl || "").trim();
    if (!value) return null;
    var parsed;
    try {
      parsed = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(value) ? value : "https://" + value);
    } catch (err) {
      return null;
    }
    var host = parsed.hostname.toLowerCase().replace(/^www\./, "");
    for (var i = 0; i < PLATFORMS.length; i += 1) {
      var platform = PLATFORMS[i];
      for (var j = 0; j < platform.hosts.length; j += 1) {
        var known = platform.hosts[j];
        if (host === known || host.endsWith("." + known)) return platform;
      }
    }
    if (/\.(mp4|webm|mov|mkv|mp3|m4a|wav)(\?|#|$)/i.test(parsed.pathname)) {
      return PLATFORMS[PLATFORMS.length - 1];
    }
    return host.indexOf(".") !== -1 ? PLATFORMS[PLATFORMS.length - 1] : null;
  }

  function platformByName(name) {
    if (!name) return null;
    var needle = String(name).toLowerCase();
    for (var i = 0; i < PLATFORMS.length; i += 1) {
      if (PLATFORMS[i].id === needle || PLATFORMS[i].name.toLowerCase() === needle) return PLATFORMS[i];
    }
    return null;
  }

  function normalizeUrlInput(raw) {
    var value = String(raw || "").trim();
    if (!value) return "";
    if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(value)) value = "https://" + value;
    try {
      var parsed = new URL(value);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
      if (parsed.hostname.indexOf(".") === -1 && parsed.hostname !== "localhost") return "";
      return parsed.href;
    } catch (err) {
      return "";
    }
  }

  function updatePlatformHint() {
    var value = els.urlInput.value.trim();
    els.clearUrlBtn.hidden = !value;
    els.urlError.hidden = true;
    els.urlField.classList.remove("is-invalid");

    if (!value) {
      els.platformIcon.innerHTML = ICONS.link;
      els.platformIcon.classList.remove("has-platform");
      els.platformHint.textContent = "Waiting for a link. Supported platforms are detected automatically.";
      return;
    }
    var platform = detectPlatform(value);
    if (platform && platform.id !== "generic") {
      els.platformIcon.innerHTML = platform.icon;
      els.platformIcon.classList.add("has-platform");
      els.platformHint.innerHTML =
        '<span class="detected">' + ICONS.check + escapeHtml(platform.name) + " link detected</span>" +
        "<span>Hit Fetch info to preview it.</span>";
    } else if (platform) {
      els.platformIcon.innerHTML = platform.icon;
      els.platformIcon.classList.add("has-platform");
      els.platformHint.innerHTML =
        '<span class="detected">' + ICONS.check + "Link recognised</span>" +
        "<span>Hit Fetch info and the server will confirm support.</span>";
    } else {
      els.platformIcon.innerHTML = ICONS.link;
      els.platformIcon.classList.remove("has-platform");
      els.platformHint.textContent = "That does not look like a complete link yet. Paste the full URL.";
    }
  }

  function showUrlError(message) {
    els.urlError.textContent = message;
    els.urlError.hidden = false;
    els.urlField.classList.add("is-invalid");
  }

  /* ---------------- quality selection ---------------- */

  function renderChips() {
    els.videoChips.innerHTML = VIDEO_QUALITIES.map(function (q) {
      var available = !state.availableHeights || state.availableHeights.indexOf(q.height) !== -1;
      var selected = state.selected.format === "mp4" && state.selected.quality === String(q.height);
      return '<button type="button" class="chip' + (selected ? " is-selected" : "") + '" role="radio" ' +
        'aria-checked="' + (selected ? "true" : "false") + '" data-quality="' + q.height + '" data-format="mp4" ' +
        (available ? "" : "disabled") + ' aria-label="' + q.height + 'p MP4' + (available ? "" : ", not available for this video") + '">' +
        "<strong>" + q.height + "p</strong><small>" + (available ? q.tag : "Unavailable") + "</small></button>";
    }).join("");

    els.audioChips.innerHTML = AUDIO_QUALITIES.map(function (q) {
      var selected = state.selected.format === "mp3" && state.selected.quality === "mp3-" + q.kbps;
      return '<button type="button" class="chip' + (selected ? " is-selected" : "") + '" role="radio" ' +
        'aria-checked="' + (selected ? "true" : "false") + '" data-quality="mp3-' + q.kbps + '" data-format="mp3" ' +
        'aria-label="MP3 ' + q.kbps + ' kbps">' +
        "<strong>" + q.kbps + " kbps</strong><small>" + q.tag + "</small></button>";
    }).join("");

    els.factSelected.textContent = state.selected.label;
  }

  function selectQuality(quality, format) {
    var label = format === "mp3"
      ? "MP3 " + quality.replace("mp3-", "") + " kbps"
      : quality + "p MP4";
    state.selected = { quality: quality, format: format, label: label };
    renderChips();
  }

  function onChipClick(event) {
    var chip = event.target.closest(".chip");
    if (!chip || chip.disabled) return;
    selectQuality(chip.getAttribute("data-quality"), chip.getAttribute("data-format"));
  }
  els.videoChips.addEventListener("click", onChipClick);
  els.audioChips.addEventListener("click", onChipClick);

  /* ---------------- fetch info ---------------- */

  function setFetching(isFetching) {
    els.fetchBtn.disabled = isFetching;
    els.fetchBtn.classList.toggle("is-loading", isFetching);
    els.fetchBtn.querySelector(".btn-label").textContent = isFetching ? "Fetching" : "Fetch info";
    els.infoSkeleton.hidden = !isFetching;
    if (isFetching) {
      els.infoEmpty.hidden = true;
      els.mediaPanel.hidden = true;
    }
  }

  function extractHeights(formats) {
    if (!Array.isArray(formats) || formats.length === 0) return null;
    var heights = [];
    formats.forEach(function (format) {
      var height = null;
      if (format && typeof format === "object") {
        height = Number(format.height || format.resolution || format.quality);
        if (!isFinite(height) && typeof format.label === "string") {
          var match = format.label.match(/(\d{3,4})\s*p/i);
          if (match) height = Number(match[1]);
        }
      } else if (typeof format === "string" || typeof format === "number") {
        var m = String(format).match(/(\d{3,4})/);
        if (m) height = Number(m[1]);
      }
      if (isFinite(height) && height > 0 && heights.indexOf(height) === -1) heights.push(height);
    });
    return heights.length ? heights : null;
  }

  function showMedia(info, url) {
    state.currentInfo = info;
    state.currentUrl = url;
    state.availableHeights = extractHeights(info.formats);

    var detected = detectPlatform(url);
    var platform = platformByName(info.platform) || detected;
    var platformName = info.platform
      ? String(info.platform)
      : (platform ? platform.name : "Web link");

    els.mediaPlatform.innerHTML =
      (platform ? platform.icon : ICONS.link) + "<span>" + escapeHtml(platformName) + "</span>";
    els.mediaTitle.textContent = info.title || "Untitled media";
    els.mediaUrl.textContent = url;
    els.mediaUrl.title = url;

    var thumb = safeMediaUrl(info.thumbnail);
    if (thumb) {
      els.mediaThumb.src = thumb;
      els.mediaThumb.alt = "Thumbnail for " + (info.title || "this media");
      els.mediaThumb.hidden = false;
      els.thumbFallback.hidden = true;
    } else {
      els.mediaThumb.removeAttribute("src");
      els.mediaThumb.hidden = true;
      els.thumbFallback.hidden = false;
    }

    var duration = formatDuration(info.duration);
    els.mediaDuration.textContent = duration;
    els.mediaDuration.hidden = !duration;
    els.factDuration.textContent = duration || "Unknown";
    els.factFormats.textContent = state.availableHeights
      ? state.availableHeights.slice().sort(function (a, b) { return a - b; }).map(function (h) { return h + "p"; }).join(", ")
      : "All qualities";
    els.qualityNote.textContent = info.progressive_available === false
      ? "Note: is source par video aur audio alag hain. Lite mode me video bina sound ke aa sakta hai, sound ke liye MP3/audio chuno."
      : (state.availableHeights
        ? "Greyed-out qualities are not offered by this source."
        : "Higher quality means a larger file.");

    // Default to 720p when available, otherwise the best quality up to 720p,
    // otherwise the highest available. Keep an MP3 choice if already picked.
    if (state.selected.format !== "mp3") {
      var heights = VIDEO_QUALITIES.map(function (q) { return q.height; })
        .filter(function (h) { return !state.availableHeights || state.availableHeights.indexOf(h) !== -1; });
      var preferred = heights.indexOf(720) !== -1
        ? 720
        : (heights.filter(function (h) { return h < 720; }).pop() || heights[heights.length - 1] || 720);
      state.selected = { quality: String(preferred), format: "mp4", label: preferred + "p MP4" };
    }

    renderChips();
    els.infoEmpty.hidden = true;
    els.mediaPanel.hidden = false;
  }

  function fetchInfo(url) {
    setFetching(true);
    return apiFetch("/info", { method: "POST", body: { url: url } })
      .catch(function (err) {
        // Auto-fallback: Lite fail ho to System Core se ek baar retry.
        if (SERVER_MODE !== "lite") throw err;
        toast("Lite fail ho gaya, System Core use ho raha hai.", "info");
        return apiFetch("/info", { method: "POST", body: { url: url }, base: BUILTIN_API_BASE })
          .then(function (info) { applyServerMode("full"); return info; });
      })
      .then(function (info) {
        setFetching(false);
        showMedia(info || {}, url);
        toast("Media found. Pick a quality and add it to the queue.", "success");
      })
      .catch(function (err) {
        setFetching(false);
        els.infoEmpty.hidden = false;
        showUrlError(err.message || "Could not fetch that link.");
        toast(err.message || "Could not fetch that link.", "error");
      });
  }

  els.fetchForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var url = normalizeUrlInput(els.urlInput.value);
    if (!url) {
      showUrlError("Paste a valid video link first, for example https://example.com/watch?v=123");
      els.urlInput.focus();
      return;
    }
    els.urlInput.value = url;
    updatePlatformHint();
    fetchInfo(url);
  });

  els.urlInput.addEventListener("input", updatePlatformHint);
  els.clearUrlBtn.addEventListener("click", function () {
    els.urlInput.value = "";
    updatePlatformHint();
    els.urlInput.focus();
  });

  els.pasteBtn.addEventListener("click", function () {
    if (!navigator.clipboard || !navigator.clipboard.readText) {
      toast("Clipboard access is not available here. Long-press or right-click the box to paste.", "info");
      els.urlInput.focus();
      return;
    }
    navigator.clipboard.readText().then(function (text) {
      if (!text || !text.trim()) {
        toast("Your clipboard is empty. Copy a video link first.", "info");
        return;
      }
      els.urlInput.value = text.trim();
      updatePlatformHint();
      var url = normalizeUrlInput(els.urlInput.value);
      if (url) {
        els.urlInput.value = url;
        updatePlatformHint();
        fetchInfo(url);
      } else {
        showUrlError("The pasted text is not a valid link.");
      }
    }).catch(function () {
      toast("Clipboard permission was denied. Paste the link manually instead.", "info");
      els.urlInput.focus();
    });
  });

  els.fetchAnotherBtn.addEventListener("click", function () {
    els.urlInput.value = "";
    state.currentInfo = null;
    state.currentUrl = "";
    els.mediaPanel.hidden = true;
    els.infoEmpty.hidden = false;
    updatePlatformHint();
    els.urlInput.focus();
    document.getElementById("downloader").scrollIntoView({ behavior: "smooth", block: "start" });
  });

  els.mediaThumb.addEventListener("error", function () {
    els.mediaThumb.hidden = true;
    els.thumbFallback.hidden = false;
  });

  /* ---------------- history ---------------- */

  function persistHistory() {
    state.history = state.history.slice(0, HISTORY_LIMIT);
    saveJson(LS_HISTORY, state.history);
  }

  function upsertHistory(entry) {
    var index = state.history.findIndex(function (item) { return item.jobId && item.jobId === entry.jobId; });
    if (index !== -1) {
      state.history[index] = Object.assign({}, state.history[index], entry);
    } else {
      state.history.unshift(entry);
    }
    persistHistory();
    renderHistory();
  }

  function renderHistory() {
    var items = Array.isArray(state.history) ? state.history : [];
    els.historyEmpty.hidden = items.length > 0;
    els.clearHistoryBtn.hidden = items.length === 0;
    els.historyList.innerHTML = items.map(function (item, index) {
      var thumb = safeMediaUrl(item.thumbnail);
      var thumbHtml = thumb
        ? '<img class="history-thumb" src="' + escapeHtml(thumb) + '" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.outerHTML=\'<span class=&quot;history-thumb-fallback&quot;></span>\'">'
        : '<span class="history-thumb-fallback">' + ICONS.play + "</span>";
      var meta = [item.platform, item.qualityLabel, item.status ? (STATUS_LABELS[item.status] || item.status) : "", formatDateTime(item.at)]
        .filter(Boolean).join("  ·  ");
      return '<li class="history-item">' + thumbHtml +
        '<div class="history-main"><p class="history-title" title="' + escapeHtml(item.title || item.url) + '">' +
        escapeHtml(item.title || item.url) + '</p><p class="history-meta">' + escapeHtml(meta) + "</p></div>" +
        '<div class="history-actions">' +
        '<button type="button" class="btn btn-ghost btn-small" data-history-reuse="' + index + '">' + ICONS.reuse + "<span>Use link</span></button>" +
        '<button type="button" class="icon-btn" data-history-remove="' + index + '" aria-label="Remove from history">' + ICONS.trash + "</button>" +
        "</div></li>";
    }).join("");
  }

  els.historyList.addEventListener("click", function (event) {
    var reuse = event.target.closest("[data-history-reuse]");
    var remove = event.target.closest("[data-history-remove]");
    if (reuse) {
      var item = state.history[Number(reuse.getAttribute("data-history-reuse"))];
      if (!item) return;
      els.urlInput.value = item.url;
      updatePlatformHint();
      document.getElementById("downloader").scrollIntoView({ behavior: "smooth", block: "start" });
      var url = normalizeUrlInput(item.url);
      if (url) fetchInfo(url);
    }
    if (remove) {
      state.history.splice(Number(remove.getAttribute("data-history-remove")), 1);
      persistHistory();
      renderHistory();
      toast("Removed from history.", "info");
    }
  });

  els.clearHistoryBtn.addEventListener("click", function () {
    state.history = [];
    persistHistory();
    renderHistory();
    toast("History cleared from this browser.", "success");
  });

  /* ---------------- queue / jobs ---------------- */

  function persistJobs() {
    var saved = [];
    state.jobs.forEach(function (entry) {
      saved.push({
        id: entry.job.id,
        url: entry.meta.url,
        title: entry.meta.title,
        thumbnail: entry.meta.thumbnail,
        platform: entry.meta.platform,
        quality: entry.meta.quality,
        format: entry.meta.format,
        qualityLabel: entry.meta.qualityLabel
      });
    });
    saveJson(LS_JOBS, saved.slice(0, HISTORY_LIMIT));
  }

  function refreshQueueChrome() {
    var count = state.jobs.size;
    els.queueEmpty.hidden = count > 0;
    els.queueCount.textContent = count === 1 ? "1 job" : count + " jobs";
    var active = 0;
    state.jobs.forEach(function (entry) {
      if (entry.job.status !== "done" && entry.job.status !== "error") active += 1;
    });
    els.navQueueBadge.hidden = active === 0;
    els.navQueueBadge.textContent = String(active);
  }

  function jobCardHtml(entry) {
    var job = entry.job;
    var meta = entry.meta;
    var thumb = safeMediaUrl(meta.thumbnail);
    var thumbHtml = thumb
      ? '<img class="job-thumb" data-role="thumb" src="' + escapeHtml(thumb) + '" alt="" loading="lazy" referrerpolicy="no-referrer">'
      : '<span class="job-thumb-fallback">' + ICONS.play + "</span>";
    return '<div class="job-top">' + thumbHtml +
      '<div class="job-main">' +
      '<h3 class="job-title">' + escapeHtml(meta.title || "Untitled media") + "</h3>" +
      '<p class="job-meta"><span>' + escapeHtml(meta.platform || "Web link") + "</span>" +
      "<span>" + escapeHtml(meta.qualityLabel) + "</span>" +
      '<span class="mono" data-role="filename"></span>' +
      '<span data-role="filesize"></span></p></div>' +
      '<span class="status-pill" data-role="status"><span class="dot"></span><span data-role="status-label"></span></span>' +
      "</div>" +
      '<div class="progress-row">' +
      '<div class="progress-track" role="progressbar" aria-label="Download progress" aria-valuemin="0" aria-valuemax="100" data-role="progress-track">' +
      '<div class="progress-fill" data-role="progress-fill"></div></div>' +
      '<span class="progress-pct" data-role="progress-pct">0%</span></div>' +
      '<p class="job-error-msg" data-role="error" hidden></p>' +
      '<div class="job-actions" data-role="actions"></div>';
  }

  function createJobCard(entry) {
    var card = document.createElement("li");
    card.className = "job-card";
    card.setAttribute("data-job-id", entry.job.id);
    card.innerHTML = jobCardHtml(entry);
    entry.card = card;

    var thumbImg = card.querySelector('[data-role="thumb"]');
    if (thumbImg) {
      thumbImg.addEventListener("error", function () {
        var fallback = document.createElement("span");
        fallback.className = "job-thumb-fallback";
        fallback.innerHTML = ICONS.play;
        thumbImg.replaceWith(fallback);
      });
    }
    els.jobList.prepend(card);
    updateJobCard(entry);
  }

  function updateJobCard(entry) {
    var job = entry.job;
    var card = entry.card;
    if (!card) return;
    var status = STATUS_LABELS[job.status] ? job.status : "queued";
    var progress = status === "done" ? 100 : clampProgress(job.progress);

    card.classList.toggle("is-done", status === "done");
    card.classList.toggle("is-error", status === "error");

    var pill = card.querySelector('[data-role="status"]');
    pill.className = "status-pill status-" + status;
    card.querySelector('[data-role="status-label"]').textContent = STATUS_LABELS[status];

    card.querySelector('[data-role="progress-fill"]').style.width = progress + "%";
    card.querySelector('[data-role="progress-pct"]').textContent = progress + "%";
    card.querySelector('[data-role="progress-track"]').setAttribute("aria-valuenow", String(progress));

    card.querySelector('[data-role="filename"]').textContent = job.filename || "";
    var size = formatBytes(job.filesize);
    card.querySelector('[data-role="filesize"]').textContent = size ? size : "";

    var errorNode = card.querySelector('[data-role="error"]');
    if (status === "error") {
      errorNode.textContent = cleanErrorMessage(job.error, "Ye download server par fail ho gaya. Neeche Retry dabakar phir try karo.");
      errorNode.hidden = false;
    } else {
      errorNode.hidden = true;
    }

    var actions = card.querySelector('[data-role="actions"]');
    var html = "";
    if (status === "done") {
      html += '<a class="btn btn-primary btn-download" href="' + escapeHtml(apiUrl("/jobs/" + encodeURIComponent(job.id) + "/file")) + '"' +
        (job.filename ? ' download="' + escapeHtml(job.filename) + '"' : " download") + ' rel="noopener">' +
        ICONS.download + "<span>Download file</span></a>";
    }
    if (status === "error") {
      html += '<button type="button" class="btn btn-ghost" data-action="retry">' + ICONS.retry + "<span>Retry</span></button>";
    }
    html += '<button type="button" class="btn btn-danger-ghost" data-action="delete">' + ICONS.trash +
      "<span>" + (status === "done" || status === "error" ? "Remove" : "Cancel &amp; remove") + "</span></button>";
    actions.innerHTML = html;

    var deleteBtn = actions.querySelector('[data-action="delete"]');
    deleteBtn.addEventListener("click", function () { deleteJob(entry, deleteBtn); });
    var retryBtn = actions.querySelector('[data-action="retry"]');
    if (retryBtn) retryBtn.addEventListener("click", function () { retryJob(entry, retryBtn); });

    refreshQueueChrome();
  }

  function stopPolling(entry) {
    if (entry.timer) {
      window.clearTimeout(entry.timer);
      entry.timer = null;
    }
  }

  function pollJob(entry) {
    stopPolling(entry);
    var interval = (window.APP_CONFIG && window.APP_CONFIG.pollIntervalMs) || 1500;
    entry.timer = window.setTimeout(function () {
      apiFetch("/jobs/" + encodeURIComponent(entry.job.id))
        .then(function (job) {
          entry.pollFailures = 0;
          entry.job = Object.assign({}, entry.job, job || {});
          updateJobCard(entry);
          if (entry.job.status === "done") {
            upsertHistory({ jobId: entry.job.id, status: "done" });
            persistJobs();
            toast("Download ready: " + (entry.meta.title || "your file"), "success");
          } else if (entry.job.status === "error") {
            upsertHistory({ jobId: entry.job.id, status: "error" });
            persistJobs();
            toast("A download failed. Check the queue for details.", "error");
          } else {
            pollJob(entry);
          }
        })
        .catch(function (err) {
          entry.pollFailures = (entry.pollFailures || 0) + 1;
          if (err.status === 404) {
            entry.job = Object.assign({}, entry.job, {
              status: "error",
              error: "This job no longer exists on the server. It may have expired or been removed."
            });
            updateJobCard(entry);
            upsertHistory({ jobId: entry.job.id, status: "error" });
            persistJobs();
            return;
          }
          if (entry.pollFailures >= 8) {
            entry.job = Object.assign({}, entry.job, {
              status: "error",
              error: cleanErrorMessage(err.message, OFFLINE_MSG)
            });
            updateJobCard(entry);
            persistJobs();
            return;
          }
          pollJob(entry);
        });
    }, interval);
  }

  function registerJob(job, meta) {
    var entry = {
      job: Object.assign({ status: "queued", progress: 0 }, job),
      meta: meta,
      card: null,
      timer: null,
      pollFailures: 0
    };
    state.jobs.set(String(entry.job.id), entry);
    createJobCard(entry);
    persistJobs();
    refreshQueueChrome();
    if (entry.job.status !== "done" && entry.job.status !== "error") pollJob(entry);
    return entry;
  }

  function removeJobLocally(entry) {
    stopPolling(entry);
    state.jobs.delete(String(entry.job.id));
    if (entry.card) entry.card.remove();
    persistJobs();
    refreshQueueChrome();
  }

  function deleteJob(entry, button) {
    button.disabled = true;
    apiFetch("/jobs/" + encodeURIComponent(entry.job.id), { method: "DELETE" })
      .then(function () {
        removeJobLocally(entry);
        toast("Job removed from the queue.", "info");
      })
      .catch(function (err) {
        if (err.status === 404) {
          removeJobLocally(entry);
          toast("Job removed from the queue.", "info");
          return;
        }
        button.disabled = false;
        toast(err.message || "Could not delete that job.", "error");
      });
  }

  function createJob(meta) {
    // Never create a queue card (fake progress) when no queue can run it.
    if (!state.backend.canDownload || state.backend.vercelLite) {
      return Promise.reject(new Error(OFFLINE_MSG));
    }
    return apiFetch("/jobs", {
      method: "POST",
      body: { url: meta.url, quality: meta.quality, format: meta.format }
    }).then(function (job) {
      if (!job || job.id == null) throw new Error("Server ne download shuru nahi kiya. Phir try karo.");
      var entry = registerJob(job, meta);
      upsertHistory({
        jobId: String(job.id),
        url: meta.url,
        title: meta.title,
        thumbnail: meta.thumbnail,
        platform: meta.platform,
        qualityLabel: meta.qualityLabel,
        status: entry.job.status,
        at: Date.now()
      });
      return entry;
    });
  }

  // Vercel-lite mode has no queue worker: the serverless endpoint redirects
  // straight to the file, so open it in a new tab. Quality uses the chip
  // values ("720", "mp3-192").
  function directDownload(meta) {
    var url = apiUrl("/download") +
      "?url=" + encodeURIComponent(meta.url) +
      "&quality=" + encodeURIComponent(meta.quality);
    var opened = window.open(url, "_blank");
    if (!opened) {
      toast("Popup block ho gaya hai. Browser me is site ke popups allow karke phir try karo.", "error");
      return false;
    }
    try { opened.opener = null; } catch (err) { /* cross-origin tab: fine */ }
    upsertHistory({
      url: meta.url,
      title: meta.title,
      thumbnail: meta.thumbnail,
      platform: meta.platform,
      qualityLabel: meta.qualityLabel,
      status: "direct",
      at: Date.now()
    });
    toast("Download naye tab me khul raha hai.", "success");
    return true;
  }

  function retryJob(entry, button) {
    // Lite mode + known online: open synchronously so popup blockers allow it.
    if (state.backend.canDownload && state.backend.vercelLite) {
      if (directDownload(entry.meta)) removeJobLocally(entry);
      return;
    }
    button.disabled = true;
    var meta = entry.meta;
    ensureBackendForDownload().then(function (ok) {
      if (!ok) {
        button.disabled = false;
        toast(OFFLINE_MSG, "error");
        return null;
      }
      if (state.backend.vercelLite) {
        button.disabled = false;
        if (directDownload(meta)) removeJobLocally(entry);
        return null;
      }
      removeJobLocally(entry);
      return createJob(meta).then(function () {
        toast("Added back to the queue.", "success");
      });
    }).catch(function (err) {
      toast(cleanErrorMessage(err && err.message, OFFLINE_MSG), "error");
    });
  }

  function queueDownload(meta) {
    els.addQueueBtn.disabled = true;
    els.addQueueBtn.classList.add("is-loading");
    return createJob(meta)
      .then(function () {
        toast("Added to queue at " + meta.qualityLabel + ".", "success");
        document.getElementById("queue-section").scrollIntoView({ behavior: "smooth", block: "start" });
      })
      .catch(function (err) {
        toast(cleanErrorMessage(err && err.message, OFFLINE_MSG), "error");
      })
      .then(function () {
        els.addQueueBtn.disabled = false;
        els.addQueueBtn.classList.remove("is-loading");
      });
  }

  els.addQueueBtn.addEventListener("click", function () {
    if (!state.currentUrl || !state.currentInfo) {
      toast("Fetch a link first, then add it to the queue.", "info");
      return;
    }
    var info = state.currentInfo;
    var detected = detectPlatform(state.currentUrl);
    var meta = {
      url: state.currentUrl,
      title: info.title || "Untitled media",
      thumbnail: safeMediaUrl(info.thumbnail),
      platform: info.platform ? String(info.platform) : (detected ? detected.name : "Web link"),
      quality: state.selected.quality,
      format: state.selected.format,
      qualityLabel: state.selected.label
    };

    // Lite mode + known online: open synchronously in the click handler so
    // popup blockers allow the new tab.
    if (state.backend.canDownload && state.backend.vercelLite) {
      directDownload(meta);
      return;
    }
    if (state.backend.canDownload) {
      queueDownload(meta);
      return;
    }
    // Offline/checking: re-check once, then either download or say plainly
    // that the server is offline. No queue card, no fake progress.
    els.addQueueBtn.disabled = true;
    els.addQueueBtn.classList.add("is-loading");
    ensureBackendForDownload().then(function (ok) {
      els.addQueueBtn.disabled = false;
      els.addQueueBtn.classList.remove("is-loading");
      if (!ok) {
        toast(OFFLINE_MSG, "error");
        return;
      }
      if (state.backend.vercelLite) directDownload(meta);
      else queueDownload(meta);
    });
  });

  function restoreJobs() {
    var saved = loadJson(LS_JOBS, []);
    if (!Array.isArray(saved)) return;
    // Oldest first so prepend() leaves the newest card on top.
    saved.slice().reverse().forEach(function (item) {
      if (!item || item.id == null || !item.url) return;
      registerJob(
        { id: item.id, status: "queued", progress: 0 },
        {
          url: item.url,
          title: item.title || "Untitled media",
          thumbnail: item.thumbnail || "",
          platform: item.platform || "Web link",
          quality: item.quality || "720",
          format: item.format || "mp4",
          qualityLabel: item.qualityLabel || "720p MP4"
        }
      );
    });
  }

  /* ---------------- platform grid ---------------- */

  function renderPlatformGrid() {
    els.platformGrid.innerHTML = PLATFORMS.map(function (platform) {
      return '<li class="platform-card">' +
        '<span class="platform-logo">' + platform.icon + "</span>" +
        "<span><strong>" + escapeHtml(platform.name) + "</strong><small>" + escapeHtml(platform.tagline) + "</small></span></li>";
    }).join("");
  }

  if (els.settingsBtn) els.settingsBtn.addEventListener("click", openPersonalMenu);
  els.modeBtns.forEach(function (btn) {
    btn.addEventListener("click", onModeButtonClick);
  });
  updateModeButtons();
  if (els.personalMenuClose) els.personalMenuClose.addEventListener("click", closePersonalMenu);
  if (els.personalApiForm) els.personalApiForm.addEventListener("submit", onPersonalApiSave);
  if (els.personalApiReset) els.personalApiReset.addEventListener("click", onPersonalApiReset);
  if (els.personalMenu) {
    els.personalMenu.addEventListener("click", function (event) {
      if (event.target === els.personalMenu) closePersonalMenu();
    });
    els.personalMenu.addEventListener("keydown", onPersonalMenuKeydown);
  }

  /* ---------------- init ---------------- */

  if (!Array.isArray(state.history)) state.history = [];
  renderPlatformGrid();
  renderChips();
  renderHistory();
  updatePlatformHint();
  restoreJobs();
  refreshQueueChrome();
  checkBackendHealth();
})();
