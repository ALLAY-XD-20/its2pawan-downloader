#!/usr/bin/env python3
"""Media Explorer Downloader — single-file FastAPI backend (full mode, for a VPS).

Queue + ffmpeg merge + true MP3 in ONE file. Runs on a VPS, NOT on Vercel
serverless (short timeouts, ephemeral filesystem, no ffmpeg there). The
frontend stays on Vercel and points here via ``apiBase`` in
``frontend/assets/js/config.js``.

Install (Debian/Ubuntu — full guide in README "Deploy on a VPS"):

    sudo apt update && sudo apt install -y ffmpeg python3 python3-venv nginx
    python3 -m venv .venv
    .venv/bin/pip install -r requirements-backend.txt
    # equivalently:
    .venv/bin/pip install fastapi "uvicorn[standard]" pydantic yt-dlp

Run:

    .venv/bin/python backend.py            # HOST/PORT from env, default 0.0.0.0:8000
    # or: .venv/bin/uvicorn backend:app --host 127.0.0.1 --port 8000 --workers 1
    curl http://127.0.0.1:8000/api/health

Production: systemd unit + nginx reverse proxy + Let's Encrypt HTTPS
(README has copy-paste units). Keep ONE worker/process: the job store is
in-memory, extra workers would each see different jobs. Behind nginx bind
127.0.0.1 and never expose port 8000 publicly.

Environment (all optional):
    HOST=0.0.0.0  PORT=8000
    CORS_ORIGINS=https://its2pawan-downloader.vercel.app
    DOWNLOAD_DIR=downloads
    MAX_FILE_SIZE_MB=500  MAX_DURATION_SECONDS=7200
    MAX_CONCURRENT_DOWNLOADS=2  FILE_EXPIRY_HOURS=48
    RATE_LIMIT_REQUESTS=30  RATE_LIMIT_WINDOW_SECONDS=60
    USE_PROXY_ROTATION=0   # opt-in: 1 = rotate public HTTP proxies on IP-block
    PROXY_LIST_URL=https://raw.githubusercontent.com/TuanMinPay/live-proxy/master/http.txt
    PROXY_MAX_RETRIES=3    # proxy attempts after direct fails (cap 5)
    PROXY_CACHE_TTL_SECONDS=3600
    BACKEND_API_KEY=            # set it to require header X-API-Key;
                                # empty = open API (a warning is logged)

Only download content you own or are licensed to download. No cookies,
login automation, PO-token tricks or DRM circumvention are used anywhere
in this file — public links only, bot-checks are reported honestly.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import mimetypes
import os
import re
import random
import shutil
import socket
import threading
import time
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger("its2pawan-downloader")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# Configuration (environment only — no secrets hard-coded)
# ---------------------------------------------------------------------------


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(os.getenv(name, "").strip())
    except ValueError:
        return default
    return value if value >= minimum else default


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _float_env(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, "").strip())
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass
class Settings:
    host: str = field(default_factory=lambda: os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0")
    port: int = field(default_factory=lambda: _int_env("PORT", 8000))
    # Exact frontend origin(s), comma-separated. Default = the live site.
    cors_origins: list[str] = field(
        default_factory=lambda: [
            o.strip()
            for o in os.getenv(
                "CORS_ORIGINS",
                "https://its2pawan-downloader.vercel.app,"
                "http://localhost:5500,http://127.0.0.1:5500,"
                "http://localhost:5173,http://127.0.0.1:5173"
            ).split(",")
            if o.strip()
        ]
    )
    download_dir: Path = field(default_factory=lambda: _download_dir())
    max_file_size_mb: int = field(default_factory=lambda: _int_env("MAX_FILE_SIZE_MB", 500))
    max_duration_seconds: int = field(
        default_factory=lambda: _int_env("MAX_DURATION_SECONDS", 7200)
    )
    max_concurrent_downloads: int = field(
        default_factory=lambda: min(8, _int_env("MAX_CONCURRENT_DOWNLOADS", 2))
    )
    file_expiry_hours: float = field(
        default_factory=lambda: _float_env("FILE_EXPIRY_HOURS", 48.0)
    )
    rate_limit_requests: int = field(
        default_factory=lambda: _int_env("RATE_LIMIT_REQUESTS", 30)
    )
    rate_limit_window_seconds: int = field(
        default_factory=lambda: _int_env("RATE_LIMIT_WINDOW_SECONDS", 60)
    )
    # Public-proxy rotation is OFF by default (untrusted third parties).
    # Operator must explicitly opt in; see ProxyPool security notes.
    use_proxy_rotation: bool = field(
        default_factory=lambda: _bool_env("USE_PROXY_ROTATION", False))
    proxy_list_url: str = field(default_factory=lambda: os.getenv(
        "PROXY_LIST_URL",
        "https://raw.githubusercontent.com/TuanMinPay/live-proxy/master/http.txt",
    ).strip())
    proxy_max_retries: int = field(default_factory=lambda: min(
        5, _int_env("PROXY_MAX_RETRIES", 3)))
    proxy_cache_ttl_seconds: int = field(default_factory=lambda: _int_env(
        "PROXY_CACHE_TTL_SECONDS", 900))
    # Optional shared secret. Empty = open API (warning logged at startup).
    backend_api_key: str = field(
        default_factory=lambda: os.getenv("BACKEND_API_KEY", "").strip()
    )

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024


def _download_dir() -> Path:
    raw = os.getenv("DOWNLOAD_DIR", "downloads").strip() or "downloads"
    path = Path(raw)
    return path if path.is_absolute() else (BASE_DIR / path)


settings = Settings()
if settings.use_proxy_rotation:
    logger.warning(
        "USE_PROXY_ROTATION=1: untrusted public proxies will be used only "
        "after a direct IP-block. Never send credentials through them.")

# ---------------------------------------------------------------------------
# Errors — always clean human JSON, never a raw 502 / stack trace
# ---------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error_body(code: str, message: str) -> dict:
    # Frontend reads message/error/detail; keep all three for other clients.
    return {"error": message, "detail": message, "message": message, "code": code}


# ---------------------------------------------------------------------------
# Security: URL allowlist, SSRF guard, rate limiter, filename sanitize
# ---------------------------------------------------------------------------

ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "youtube.com", "youtu.be", "youtube-nocookie.com",
        "instagram.com", "instagr.am", "facebook.com", "fb.watch", "fb.com",
        "tiktok.com", "x.com", "twitter.com", "vimeo.com",
        "dailymotion.com", "dai.ly", "twitch.tv", "reddit.com", "redd.it",
    }
)
PLATFORM_NAMES = {
    "youtube.com": "YouTube", "youtu.be": "YouTube",
    "youtube-nocookie.com": "YouTube",
    "instagram.com": "Instagram", "instagr.am": "Instagram",
    "facebook.com": "Facebook", "fb.watch": "Facebook", "fb.com": "Facebook",
    "tiktok.com": "TikTok", "x.com": "X (Twitter)",
    "twitter.com": "X (Twitter)", "vimeo.com": "Vimeo",
    "dailymotion.com": "Dailymotion", "dai.ly": "Dailymotion",
    "twitch.tv": "Twitch", "reddit.com": "Reddit", "redd.it": "Reddit",
}
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".home", ".lan")
_YOUTUBE_HOSTS = ("youtube.com", "youtu.be")
# Legit yt-dlp player clients, best-first for a datacenter IP with no
# cookies/PO token. One bot-blocked -> next; never a login bypass.
YOUTUBE_CLIENTS = ("default", "ios_producer", "android_vr")
_TERMINAL_CODES = {"private_media", "drm_protected", "media_unavailable",
                   "unsupported_url", "no_media", "file_too_large",
                   "too_long", "live_not_supported", "format_gone"}


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_multicast or ip.is_reserved or ip.is_unspecified
    )


def _host_is_private(host: str) -> bool:
    """localhost names and private/reserved IP literals.

    DNS answers are deliberately NOT checked: the domain allowlist below
    is the SSRF guard (only known platform domains can be fetched at all),
    and fake-IP proxy DNS (198.18.0.0/15 answers) would otherwise make
    every legitimate platform look "private" and break the API."""
    if host in {"localhost", "broadcasthost"} or host.endswith(_BLOCKED_SUFFIXES):
        return True
    try:
        return _ip_is_blocked(ipaddress.ip_address(host))
    except ValueError:
        return False  # DNS name, checked against the allowlist instead


# ---------------------------------------------------------------------------
# Optional public-proxy rotation (opt-in, OFF by default)
#
# SECURITY: the proxy list is UNTRUSTED third-party data. Public proxies can
# see connection metadata (and plain-HTTP traffic), may be slow, dead, or
# malicious, and must never receive credentials. This backend never sends
# cookies/login/API keys through them (public links only), only http://
# proxies with public IP literals are accepted (no credentials, no private/
# reserved IPs, no DNS names -> no rebinding), rotation only runs after a
# direct attempt is IP-blocked, and retries are capped. Enable only with
# USE_PROXY_ROTATION=1 if the operator accepts that trade-off.
# ---------------------------------------------------------------------------

_PROXY_LINE_RE = re.compile(r"^(?:http://)?(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})$")


def parse_proxy_line(line: str) -> Optional[str]:
    """'1.2.3.4:8080' / 'http://1.2.3.4:8080' -> 'http://1.2.3.4:8080'.

    Anything else (credentials, https/socks, hostnames, private IPs,
    paths, junk) is rejected."""
    match = _PROXY_LINE_RE.match((line or "").strip())
    if not match:
        return None
    host, port_text = match.groups()
    try:
        ip = ipaddress.ip_address(host)
        port = int(port_text)
    except ValueError:
        return None
    if (not ip.is_global or _ip_is_blocked(ip) or host == "5.83.134.130"
            or port not in (80, 443, 3128, 8080, 8081, 8888, 9000, 1080)):
        return None
    return f"http://{host}:{port}"


def parse_proxy_list(text: str, limit: int = 2000) -> list[str]:
    seen: dict[str, None] = {}
    for line in (text or "").splitlines():
        proxy = parse_proxy_line(line)
        if proxy:
            seen.setdefault(proxy, None)
        if len(seen) >= limit:
            break
    return list(seen)


try:
    from urllib.request import HTTPRedirectHandler as _HTTPRedirectHandler
except Exception:
    _HTTPRedirectHandler = object
class _NoRedirect(_HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # list URLs must not redirect (SSRF/downgrade guard)

DEFAULT_PROXY_LIST_URLS = (
    "https://raw.githubusercontent.com/roosterkid/openproxylist/main/HTTPS_RAW.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/ProxyScrape/free-proxy-list/main/proxies/protocols/https/data.txt",
    "https://raw.githubusercontent.com/maximilianfeix/free-proxy-list/main/https.txt",
    "https://raw.githubusercontent.com/zloi-user/hideip.me/main/connect.txt",
    "https://raw.githubusercontent.com/iplocate/free-proxy-list/main/protocols/http.txt",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/TuanMinPay/live-proxy/master/http.txt",
    "https://raw.githubusercontent.com/mmpx12/proxy-list/master/http.txt",
    "https://raw.githubusercontent.com/vakhov/fresh-proxy-list/master/https.txt",
)
def _proxy_list_urls():
    raw = os.getenv("PROXY_LIST_URLS", "").strip()
    urls = [u.strip() for u in raw.split(",") if u.strip()] if raw else list(DEFAULT_PROXY_LIST_URLS)
    legacy = os.getenv("PROXY_LIST_URL", "").strip() or settings.proxy_list_url
    if legacy and legacy not in urls: urls.insert(0, legacy)
    # Strict allowlist: https + raw.githubusercontent.com only, no creds/port.
    out = []
    for u in urls[:10]:
        p = urlparse(u)
        if p.scheme == "https" and not p.username and not p.password and p.hostname == "raw.githubusercontent.com" and p.port in (None, 443):
            out.append(u)
    return out

class ProxyPool:
    """Multi-source live pool: auto-refresh, background probe, fastest first.
    Sources merged+d deduped, /tmp cache, stale fallback. Scores: latency
    EWMA + success/fail; background daemon probes on warm instances."""
    TTL = 900  # overridden by settings in _load
    def __init__(self):
        self._lock = threading.Lock(); self._proxies = []
        self._fetched_at = 0.0; self._cooldown = {}; self._scores = {}
        self._sources_ok = 0; self._bg_started = False
    def _cache_file(self):
        return settings.download_dir / ".proxy-cache.txt"
    def _fetch_one(self, url):
        req = Request(url, headers={"User-Agent": "media-explorer-downloader"})
        with build_opener(ProxyHandler({}), _NoRedirect()).open(req, timeout=6) as resp:
            raw = resp.read(2*1024*1024+1)
        if len(raw) > 2*1024*1024: return []
        return parse_proxy_list(raw.decode("utf-8", "ignore"), limit=4000)
    def _fetch_remote(self):
        urls = _proxy_list_urls(); merged = {}; ok = 0
        if urls:
            with ThreadPoolExecutor(max_workers=min(8, len(urls))) as ex:
                for proxies in ex.map(lambda u: _safe(self._fetch_one, u), urls):
                    if proxies: ok += 1
                    for p in proxies[:1000]:  # per-source quota
                        ip = urlparse(p).hostname
                        if sum(1 for q in merged if urlparse(q).hostname == ip) >= 3: continue
                        merged.setdefault(p, None)
        self._sources_ok = ok
        return list(merged)[:6000]
    def _load(self, force=False):
        now = time.time()
        ttl = max(300, settings.proxy_cache_ttl_seconds)
        if self._proxies and not force and now - self._fetched_at < ttl:
            return self._proxies
        proxies = []; cache = self._cache_file()
        if not force:
            try:
                if cache.is_file() and now - cache.stat().st_mtime < ttl:
                    proxies = parse_proxy_list(cache.read_text(errors="ignore"), limit=6000)
            except OSError: proxies = []
        if not proxies:
            proxies = self._fetch_remote()
            if not proxies:
                try:
                    if cache.is_file(): proxies = parse_proxy_list(cache.read_text(errors="ignore"), limit=6000)
                except OSError: proxies = []
            elif proxies:
                try:
                    cache.parent.mkdir(parents=True, exist_ok=True); cache.write_text(chr(10).join(proxies) + chr(10))
                except OSError: pass
        if proxies:
            with self._lock:
                self._proxies = proxies; self._fetched_at = now
            self._start_background()
        return self._proxies
    def _start_background(self):
        if self._bg_started or not settings.use_proxy_rotation: return
        self._bg_started = True
        threading.Thread(target=self._background_loop, daemon=True).start()
    def _background_loop(self):
        while True:
            try:
                self._probe_batch(limit=48)
                time.sleep(240)
                if time.time() - self._fetched_at >= max(300, settings.proxy_cache_ttl_seconds): self._load(force=True)
            except Exception:
                time.sleep(240)
    @staticmethod
    def _tcp_latency(proxy, timeout=1.2):
        p = urlparse(proxy); start = time.monotonic()
        try:
            with socket.create_connection((p.hostname, p.port), timeout=timeout):
                return (time.monotonic() - start) * 1000
        except OSError: return None
    _tcp_ok = staticmethod(lambda proxy, timeout=1.5: ProxyPool._tcp_latency(proxy, timeout) is not None)
    def _record(self, proxy, latency_ms=None, success=None):
        with self._lock:
            s = self._scores.setdefault(proxy, {"latency": None, "ok": 0, "fail": 0})
            if latency_ms is not None:
                s["latency"] = latency_ms if s["latency"] is None else 0.6*s["latency"] + 0.4*latency_ms
            if success is True: s["ok"] += 1
            if success is False: s["fail"] += 1
    def _rank(self, proxy):
        s = self._scores.get(proxy)
        if not s or s["latency"] is None: return (2, random.random())
        penalty = s["fail"] * 250 - s["ok"] * 100
        return (0 if s["ok"] else 1, s["latency"] + penalty)
    def _probe_batch(self, limit=48, exclude=None):
        exclude = exclude or set(); now = time.time()
        candidates = [p for p in list(self._load()) if p not in exclude and self._cooldown.get(p, 0) <= now]
        known = sorted([p for p in candidates if p in self._scores], key=self._rank)
        unknown = [p for p in candidates if p not in self._scores]; random.shuffle(unknown)
        batch = (known[:limit//2] + unknown[:limit])[:limit]
        if not batch: return []
        live = []
        with ThreadPoolExecutor(max_workers=24) as ex:
            for proxy, latency in zip(batch, ex.map(self._tcp_latency, batch)):
                if latency is None: self.mark_bad(proxy, cooldown_seconds=900)
                else:
                    self._record(proxy, latency); live.append((self._rank(proxy), proxy))
        return [p for _, p in sorted(live)]
    def next_proxy(self, exclude=None):
        if not settings.use_proxy_rotation: return None
        exclude = exclude or set(); now = time.time()
        ranked = sorted([p for p in list(self._load()) if p not in exclude
                         and self._cooldown.get(p, 0) <= now
                         and self._scores.get(p, {}).get("latency") is not None], key=self._rank)
        if ranked: return random.choice(ranked[:5])
        live = self._probe_batch(limit=32, exclude=exclude)
        return random.choice(live[:5]) if live else None
    def mark_good(self, proxy):
        if proxy: self._record(proxy, success=True)
    def mark_bad(self, proxy, cooldown_seconds=600):
        if proxy:
            self._record(proxy, success=False)
            with self._lock: self._cooldown[proxy] = time.time() + cooldown_seconds
    def status(self):
        live = [s for s in self._scores.values() if s.get("latency") is not None]
        return {"proxy_rotation_enabled": bool(settings.use_proxy_rotation),
                "proxy_pool_size": len(self._proxies),
                "proxy_sources": len(_proxy_list_urls()),
                "proxy_sources_ok": self._sources_ok,
                "proxy_live_checked": len(live),
                "proxy_fastest_ms": round(min(s["latency"] for s in live)) if live else None,
                "proxy_auto_refresh_seconds": max(300, settings.proxy_cache_ttl_seconds),
                "proxy_max_retries": settings.proxy_max_retries}

def _safe(fn, arg):
    try: return fn(arg)
    except Exception: return []

proxy_pool = ProxyPool()
if settings.use_proxy_rotation:
    threading.Thread(target=lambda: proxy_pool._load(), daemon=True).start()


def validate_url(url: Any) -> str:
    """Allowlist + SSRF validation. Raises ApiError with a human message."""
    if not isinstance(url, str) or not url.strip():
        raise ApiError(400, "url_required", "Please paste a video link first.")
    url = url.strip()
    if len(url) > 2048:
        raise ApiError(400, "url_too_long", "That link is too long.")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ApiError(400, "bad_scheme", "Only http and https links are supported.")
    if parsed.username or parsed.password:
        raise ApiError(400, "bad_url", "Links with embedded credentials are not allowed.")
    try:
        port = parsed.port
    except ValueError:
        raise ApiError(400, "bad_url", "That link looks invalid.") from None
    if port is not None and port not in {80, 443}:
        raise ApiError(400, "bad_port", "Only standard web ports (80/443) are allowed.")
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise ApiError(400, "bad_url", "That link has no host.")
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        raise ApiError(400, "bad_url", "That link's host is invalid.") from None
    if _host_is_private(host):
        raise ApiError(400, "blocked_host", "Local and private network links are blocked.")
    if not any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS):
        raise ApiError(
            422, "unsupported_site",
            "Unsupported site. Supported: YouTube, Instagram, Facebook, "
            "TikTok, X/Twitter, Vimeo, Dailymotion, Twitch and Reddit.",
        )
    return url


def platform_name(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for domain, name in PLATFORM_NAMES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return "Web link"


def _is_youtube(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in _YOUTUBE_HOSTS)


class RateLimiter:
    """Per-IP fixed-window limiter. Single-process only (by design here)."""

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = max(1, limit)
        self.window = max(1, window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                return False, max(1, int(bucket[0] + self.window - now) + 1)
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_rate_limiter = RateLimiter(settings.rate_limit_requests,
                            settings.rate_limit_window_seconds)

_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def sanitize_filename(title: str, ext: str, fallback: str = "download") -> str:
    """Safe download filename from an untrusted media title."""
    name = _UNSAFE_FILENAME.sub(" ", str(title or "")).strip(" .")
    name = re.sub(r"\s+", " ", name)[:120].strip(" .") or fallback
    ext = re.sub(r"[^a-z0-9]", "", str(ext or "").lower()) or "mp4"
    return f"{name}.{ext}"


# ---------------------------------------------------------------------------
# yt-dlp extraction (info) with YouTube player-client fallback
# ---------------------------------------------------------------------------


class _SilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def _load_yt_dlp():
    try:
        import yt_dlp
    except ImportError as exc:
        raise ApiError(
            503, "engine_missing",
            "yt-dlp is not installed on the server. "
            "Install it with: pip install -U yt-dlp",
        ) from exc
    return yt_dlp


def _base_opts(client: Optional[str] = None, proxy: Optional[str] = None) -> dict:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 2,
        "fragment_retries": 2,
        "logger": _SilentLogger(),
        "nocheckcertificate": False,
        "windowsfilenames": True,
        # No cookiefile / username / password / PO token: public links only.
    }
    if client:
        opts["extractor_args"] = {"youtube": {"player_client": [client]}}
    opts["proxy"] = proxy or ""  # pin: no env HTTP_PROXY leak
    if proxy:
        opts["socket_timeout"] = 12
    return opts


def _has_usable_format(info: dict) -> bool:
    """False when a client returned only storyboards (PO-token/JS formats
    skipped) — that is not a usable success, try the next client."""
    for fmt in info.get("formats") or []:
        if not fmt.get("url") or fmt.get("protocol") not in (None, "http", "https"):
            continue
        if fmt.get("ext") in ("mhtml", "jpg", "png", "webp") or fmt.get("has_drm"):
            continue
        height, width = fmt.get("height"), fmt.get("width")
        effective = min(width, height) if width and height else height
        if effective and effective >= 144:
            return True
        if fmt.get("vcodec") == "none" and (fmt.get("abr") or fmt.get("tbr")):
            return True
    return bool(info.get("url"))


def _extract_once(url: str, client: Optional[str] = None,
                  proxy: Optional[str] = None) -> dict:
    yt_dlp = _load_yt_dlp()
    opts = _base_opts(client, proxy)
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise ApiError(422, "no_media", "No downloadable media was found at that link.")
    if info.get("_type") == "playlist" or info.get("entries"):
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ApiError(422, "no_media", "That playlist/link has no playable media.")
        info = entries[0]
    if client and not _has_usable_format(info):
        raise ApiError(503, "platform_blocked",
                       "YouTube returned no usable format for this server.")
    return info


def map_extract_error(exc: Exception, url: str) -> ApiError:
    """yt-dlp/platform failure -> clean human error (never a raw 502)."""
    if isinstance(exc, ApiError):
        return exc
    text = str(exc).lower()
    platform = platform_name(url)
    if any(k in text for k in ("proxy", "407", "tunnel", "socks")):
        return ApiError(503, "proxy_unavailable",
                        "The download route is unavailable right now. Please try again.")
    if "drm" in text:
        return ApiError(422, "drm_protected",
                        "This media is DRM-protected and cannot be downloaded.")
    if any(k in text for k in ("private video", "private account",
                                "this account is private")):
        return ApiError(403, "private_media",
                        f"This {platform} post is private, so it cannot be fetched.")
    if any(k in text for k in (
        "login required", "log in", "sign in", "cookies", "not a bot",
        "captcha", "age-restricted", "confirm your age", "rate-limit",
        "rate limit", "too many requests", "http error 429", "http error 401",
        "http error 403", "blocked",
    )):
        return ApiError(
            503, "platform_blocked",
            f"{platform} is bot-checking this server's IP and asking it to "
            "sign in, so the link could not be fetched here even though it "
            "may be public. This is not a problem with your link; please do "
            "not share login or cookies. Try again later or use another "
            "supported site.",
        )
    if any(k in text for k in (
        "unavailable", "removed", "deleted", "does not exist", "not found",
        "http error 404", "no longer available",
    )):
        return ApiError(404, "media_unavailable",
                        "That media is unavailable, removed, or the link is wrong.")
    if "requested format is not available" in text or "no video formats" in text:
        return ApiError(
            503, "platform_blocked",
            f"{platform} returned no usable format for this server "
            "(its IP/client is restricted). This is not a problem with "
            "your link; please do not share login or cookies.",
        )
    if any(k in text for k in ("unsupported url", "no suitable extractor")):
        return ApiError(422, "unsupported_url",
                        "That link type is not supported. Try a direct public post/video link.")
    if any(k in text for k in ("timed out", "timeout", "connection", "network",
                                "temporarily", "ssl", "certificate")):
        return ApiError(503, "upstream_timeout",
                        f"{platform} took too long to respond. Please try again.")
    return ApiError(503, "extract_failed",
                    f"Could not fetch info from {platform} right now. "
                    "Check the link is public and try again.")


def _is_blocked_error(exc: Exception, url: str) -> bool:
    return map_extract_error(exc, url).code in (
        "platform_blocked", "proxy_unavailable", "upstream_timeout")


def extract_info(url: str) -> dict:
    """Info extract; direct first, then (opt-in) proxy rotation on IP-block.

    YouTube direct tries default -> ios_producer -> android_vr. Only if the
    server IP looks blocked and USE_PROXY_ROTATION=1, up to
    PROXY_MAX_RETRIES public proxies are tried (default client)."""
    clients: list[Optional[str]] = (
        list(YOUTUBE_CLIENTS) if _is_youtube(url) else [None])
    last_error: Optional[Exception] = None
    for client in clients:
        try:
            return _extract_once(url, client)
        except Exception as exc:
            last_error = exc
            if map_extract_error(exc, url).code in _TERMINAL_CODES:
                raise map_extract_error(exc, url) from exc
    assert last_error is not None
    if settings.use_proxy_rotation and urlparse(url).scheme == "https" and _is_blocked_error(last_error, url):
        tried: set = set()
        for _ in range(settings.proxy_max_retries):
            proxy = proxy_pool.next_proxy(exclude=tried)
            if not proxy:
                break
            tried.add(proxy)
            try:
                result = _extract_once(url, clients[0], proxy)
                proxy_pool.mark_good(proxy)
                return result
            except Exception as exc:
                last_error = exc
                proxy_pool.mark_bad(proxy)
                if map_extract_error(exc, url).code in _TERMINAL_CODES:
                    break
    raise map_extract_error(last_error, url)

def _format_summary(fmt: dict) -> dict:
    # Portrait reels are e.g. 720x1280: quality height is the short side.
    real_height, width = fmt.get("height"), fmt.get("width")
    height = min(width, real_height) if width and real_height else real_height
    return {
        "format_id": fmt.get("format_id"),
        "ext": fmt.get("ext"),
        "height": height,
        "real_height": real_height,
        "width": width,
        "resolution": f"{width}x{real_height}" if width and real_height else None,
        "fps": fmt.get("fps"),
        "vcodec": fmt.get("vcodec"),
        "acodec": fmt.get("acodec"),
        "has_video": fmt.get("vcodec") != "none",
        "has_audio": fmt.get("acodec") != "none",
        "abr": fmt.get("abr"),
        "tbr": fmt.get("tbr"),
        "filesize": fmt.get("filesize") or fmt.get("filesize_approx"),
        "format_note": fmt.get("format_note"),
        "protocol": fmt.get("protocol"),
    }


def info_payload(url: str, info: dict) -> dict:
    """Shape matched to frontend/assets/js/app.js (direct stream URLs are
    never exposed — only format metadata)."""
    formats = [_format_summary(f) for f in (info.get("formats") or [])
               if f.get("url") and f.get("protocol") in (None, "http", "https")
               and f.get("ext") not in ("mhtml", "jpg", "png", "webp")]
    formats.sort(key=lambda f: (f["height"] or 0, f["tbr"] or 0), reverse=True)
    heights = sorted({f["height"] for f in formats if f["has_video"] and f["height"]})
    thumbnail = info.get("thumbnail")
    if not thumbnail and info.get("thumbnails"):
        thumbnail = info["thumbnails"][-1].get("url")
    return {
        "id": info.get("id"),
        "title": info.get("title") or "Untitled media",
        "uploader": info.get("uploader") or info.get("channel"),
        "thumbnail": thumbnail,
        "duration": info.get("duration"),
        "view_count": info.get("view_count"),
        "webpage_url": info.get("webpage_url") or url,
        "platform": platform_name(url),
        "extractor": info.get("extractor_key") or info.get("extractor"),
        "formats": formats[:60],
        "available_heights": heights,
        "audio_available": any(f["has_audio"] for f in formats),
        # Full mode merges video+audio with ffmpeg, so this is True even
        # for DASH-only sources (False would show the lite-mode warning).
        "progressive_available": True,
        "mode": "vps-full",
        "note": "Full mode: queued download, ffmpeg merge, true MP3 extract.",
    }


def _check_duration(info: dict) -> None:
    duration = info.get("duration")
    if duration and duration > settings.max_duration_seconds:
        raise ApiError(
            422, "too_long",
            f"Video is too long (max {settings.max_duration_seconds // 60} minutes).",
        )
    if info.get("is_live"):
        raise ApiError(422, "live_not_supported",
                       "Live streams cannot be downloaded.")


# ---------------------------------------------------------------------------
# Jobs: in-memory store + thread-pool queue + expiry cleanup
# ---------------------------------------------------------------------------

ACTIVE_STATUSES = frozenset({"queued", "downloading", "processing"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Job:
    url: str
    quality: str = "720p"
    format: str = "mp4"
    format_id: Optional[str] = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "queued"  # queued|downloading|processing|done|error|cancelled
    progress: float = 0.0
    title: Optional[str] = None
    thumbnail: Optional[str] = None
    duration: Optional[float] = None
    ext: Optional[str] = None
    file_path: Optional[str] = None  # server-side only, never sent to clients
    file_name: Optional[str] = None
    file_size: Optional[int] = None
    error: Optional[str] = None
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    expires_at: Optional[datetime] = None
    cancel_event: threading.Event = field(default_factory=threading.Event,
                                          repr=False)

    def touch(self) -> None:
        self.updated_at = _now()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "url": self.url,
            "quality": self.quality,
            "format": self.format,
            "format_id": self.format_id,
            "status": self.status,
            "progress": round(max(0.0, min(100.0, self.progress)), 1),
            "title": self.title,
            "thumbnail": self.thumbnail,
            "duration": self.duration,
            "ext": self.ext,
            "file_name": self.file_name,
            "filename": self.file_name,
            "file_size": self.file_size,
            "filesize": self.file_size,
            "error": self.error,
            "download_url": f"/api/jobs/{self.id}/file" if self.status == "done" else None,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class JobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def create(self, url: str, quality: str, format: str,
               format_id: Optional[str]) -> Job:
        job = Job(url=url, quality=quality, format=format, format_id=format_id)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, limit: int = 50, offset: int = 0,
             status: Optional[str] = None) -> list[Job]:
        with self._lock:
            jobs = sorted(self._jobs.values(),
                          key=lambda j: j.created_at, reverse=True)
        if status:
            jobs = [j for j in jobs if j.status == status]
        return jobs[offset:offset + limit]

    def all(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())

    def count(self) -> int:
        with self._lock:
            return len(self._jobs)

    def delete(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.pop(job_id, None)


store = JobStore()
_executor = ThreadPoolExecutor(
    max_workers=settings.max_concurrent_downloads,
    thread_name_prefix="download-worker",
)
_cleanup_stop = threading.Event()


class _Cancelled(Exception):
    pass


def _parse_height(quality: str) -> Optional[int]:
    match = re.fullmatch(r"(\d{3,4})p?", str(quality).strip().lower())
    return int(match.group(1)) if match else None


def _parse_bitrate(quality: str) -> int:
    match = re.search(r"(\d{2,3})", str(quality))
    value = int(match.group(1)) if match else 192
    return value if value in (128, 192, 320) else 192


def build_format_selector(fmt: str, quality: str,
                          info: Optional[dict] = None) -> str:
    """Nearest-lower quality: cap at the requested height; if every stream
    is taller, cap at the smallest available height instead of failing."""
    if fmt == "mp3":
        return "bestaudio/best"
    height = _parse_height(quality)
    if height is None:  # best
        return ("bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo+bestaudio/best[ext=mp4]/best")
    cap = height
    if info:
        heights = sorted({
            min(f["width"], f["height"]) if f.get("width") and f.get("height")
            else f.get("height")
            for f in (info.get("formats") or [])
            if f.get("height") and f.get("vcodec") != "none"
        } - {None})
        lower = [h for h in heights if h <= height]
        cap = max(lower) if lower else (min(heights) if heights else height)
    return (
        f"bestvideo[height<={cap}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={cap}]+bestaudio/"
        f"best[height<={cap}][ext=mp4]/best[height<={cap}]"
    )


def _selector_for_format_id(info: dict, format_id: str, fmt: str) -> str:
    entry = next((f for f in (info.get("formats") or [])
                  if str(f.get("format_id")) == format_id), None)
    if entry is None:
        raise ApiError(422, "format_gone",
                       "The selected format is no longer available. "
                       "Please fetch the link again and retry.")
    if fmt == "mp3":
        return format_id
    has_video = str(entry.get("vcodec") or "none") != "none"
    has_audio = str(entry.get("acodec") or "none") != "none"
    return f"{format_id}+bestaudio/{format_id}" if has_video and not has_audio \
        else format_id


def _job_dir(job_id: str) -> Path:
    # job_id is our own uuid hex; still guard against path tricks.
    safe = re.sub(r"[^a-f0-9]", "", job_id)[:64] or "job"
    return settings.download_dir / safe


def _discard_job_files(job: Job) -> None:
    shutil.rmtree(_job_dir(job.id), ignore_errors=True)
    job.file_path = None


def _find_output(out_dir: Path) -> Optional[Path]:
    candidates = [
        p for p in out_dir.iterdir()
        if p.is_file() and p.stat().st_size > 0
        and not p.name.endswith((".part", ".ytdl", ".temp"))
    ] if out_dir.is_dir() else []
    if not candidates:
        return None
    # Prefer the finished container over leftover fragments.
    candidates.sort(key=lambda p: (p.suffix.lower() in (".mp4", ".mp3"),
                                   p.stat().st_size), reverse=True)
    return candidates[0]


def _download_once(job: Job, client: Optional[str],
                   proxy: Optional[str] = None) -> dict:
    """One full download attempt (probe -> download -> merge/extract)."""
    yt_dlp = _load_yt_dlp()
    if shutil.which("ffmpeg") is None:
        raise ApiError(503, "ffmpeg_missing",
                       "ffmpeg is not installed on the server, so downloads "
                       "cannot be processed. Install it: sudo apt install ffmpeg")
    out_dir = _job_dir(job.id)
    out_dir.mkdir(parents=True, exist_ok=True)

    info = _extract_once(job.url, client, proxy)
    _check_duration(info)
    if job.cancel_event.is_set():
        raise _Cancelled()
    job.title = info.get("title") or job.title
    job.thumbnail = info.get("thumbnail") or job.thumbnail
    job.duration = info.get("duration") or job.duration
    job.touch()

    opts = _base_opts(client, proxy)
    opts.update({
        "outtmpl": str(out_dir / "download.%(ext)s"),
        "max_filesize": settings.max_file_size_bytes,
        "concurrent_fragment_downloads": 4,
        "format": (_selector_for_format_id(info, job.format_id, job.format)
                   if job.format_id
                   else build_format_selector(job.format, job.quality, info)),
    })
    if job.format == "mp3":
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": f"{_parse_bitrate(job.quality)}K",
        }]
    else:
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [{
            "key": "FFmpegVideoRemuxer",
            "preferedformat": "mp4",  # yt-dlp's own (mis)spelling
        }]

    def progress_hook(data: dict) -> None:
        if job.cancel_event.is_set():
            raise _Cancelled()
        if data.get("status") == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            done = data.get("downloaded_bytes") or 0
            if done > settings.max_file_size_bytes:
                raise ApiError(
                    422, "file_too_large",
                    f"This file is larger than the "
                    f"{settings.max_file_size_mb} MB size limit. "
                    "Try a lower quality.")
            if total:
                # Reserve last 5% for merge/extract; never go backwards
                # when the audio stream starts after the video stream.
                job.progress = max(job.progress,
                                   min(95.0, done / total * 95.0))
                job.touch()
        elif data.get("status") == "finished":
            job.status = "processing"
            job.progress = max(job.progress, 95.0)
            job.touch()

    def postprocessor_hook(data: dict) -> None:
        if job.cancel_event.is_set():
            raise _Cancelled()
        if data.get("status") == "started":
            job.status = "processing"
            job.touch()

    opts["progress_hooks"] = [progress_hook]
    opts["postprocessor_hooks"] = [postprocessor_hook]

    with yt_dlp.YoutubeDL(opts) as ydl:
        result = ydl.extract_info(job.url, download=True)
    if job.cancel_event.is_set():
        raise _Cancelled()

    output = _find_output(out_dir)
    if output is None:
        raise ApiError(503, "no_file",
                       "Download finished but no file was produced. Please try again.")
    if output.stat().st_size > settings.max_file_size_bytes:
        output.unlink(missing_ok=True)
        raise ApiError(
            422, "file_too_large",
            f"This file is larger than the {settings.max_file_size_mb} MB "
            "size limit. Try a lower quality.",
        )
    ext = output.suffix.lstrip(".").lower() or job.format
    final_name = sanitize_filename(job.title or "download", ext)
    final_path = out_dir / final_name
    if output.resolve() != final_path.resolve():
        if final_path.exists():
            final_path.unlink()
        output.rename(final_path)
    # Remove any fragments/partials left beside the finished file.
    for leftover in out_dir.iterdir():
        if leftover.is_file() and leftover.name != final_name:
            leftover.unlink(missing_ok=True)
    return {
        "file_path": str(final_path.resolve()),
        "file_name": final_name,
        "file_size": final_path.stat().st_size,
        "ext": ext,
        "title": job.title,
    }


def run_job(job: Job) -> None:
    """Worker entry point (thread pool). Never raises."""
    if job.cancel_event.is_set():
        job.status = "cancelled"
        job.touch()
        return
    try:
        validate_url(job.url)  # re-validate in worker, not only at API
    except ApiError as exc:
        job.status, job.error = "error", exc.message
        job.touch()
        return
    job.status = "downloading"
    job.progress = 0.0
    job.error = None
    job.touch()
    clients: list[Optional[str]] = (
        list(YOUTUBE_CLIENTS) if _is_youtube(job.url) else [None]
    )
    last_error: Optional[Exception] = None
    attempts: list[tuple[Optional[str], Optional[str]]] = [
        (client, None) for client in clients]
    tried_proxies: set = set()
    attempt_index = 0
    while attempt_index < len(attempts):
        client, proxy = attempts[attempt_index]
        attempt_index += 1
        job.progress = 0.0
        job.status = "downloading"
        try:
            result = _download_once(job, client, proxy)
        except _Cancelled:
            job.status = "cancelled"
            job.touch()
            _discard_job_files(job)
            logger.info("Job %s cancelled", job.id)
            return
        except Exception as exc:  # bot-block etc: next client, clean slate
            last_error = exc
            _discard_job_files(job)
            if job.cancel_event.is_set():
                job.status = "cancelled"
                job.touch()
                return
            if proxy:
                proxy_pool.mark_bad(proxy)
            if map_extract_error(exc, job.url).code in _TERMINAL_CODES:
                break
            # Direct attempts exhausted + IP-blocked -> queue proxy retries.
            if (attempt_index >= len(attempts)
                    and settings.use_proxy_rotation
                    and urlparse(job.url).scheme == "https"
                    and _is_blocked_error(exc, job.url)
                    and len(tried_proxies) < settings.proxy_max_retries):
                next_proxy = proxy_pool.next_proxy(exclude=tried_proxies)
                if next_proxy:
                    tried_proxies.add(next_proxy)
                    attempts.append((clients[0], next_proxy))
            continue
        if proxy:
            proxy_pool.mark_good(proxy)
        job.file_path = result["file_path"]
        job.file_name = result["file_name"]
        job.file_size = result["file_size"]
        job.ext = result["ext"]
        job.status = "done"
        job.progress = 100.0
        job.expires_at = datetime.fromtimestamp(
            time.time() + settings.file_expiry_hours * 3600, tz=timezone.utc)
        job.error = None
        job.touch()
        logger.info("Job %s done: %s (%s bytes)",
                    job.id, job.file_name, job.file_size)
        return
    error = map_extract_error(last_error or Exception("unknown"), job.url)
    job.status = "error"
    job.error = error.message
    job.touch()
    logger.warning("Job %s failed: %s", job.id, error.message)


def enqueue_job(job: Job) -> None:
    _executor.submit(run_job, job)


def cleanup_expired() -> int:
    """Delete finished/errored jobs + files older than FILE_EXPIRY_HOURS."""
    cutoff = time.time() - settings.file_expiry_hours * 3600
    removed = 0
    for job in store.all():
        if job.status in ACTIVE_STATUSES:
            continue
        if job.updated_at.timestamp() < cutoff:
            store.delete(job.id)
            _discard_job_files(job)
            removed += 1
    # Orphan folders from a previous process (jobs are in-memory).
    if settings.download_dir.is_dir():
        known = {job.id for job in store.all()}
        for child in settings.download_dir.iterdir():
            if (child.is_dir() and child.name not in known
                    and child.stat().st_mtime < cutoff):
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
    return removed


def _cleanup_loop() -> None:
    while not _cleanup_stop.wait(3600):
        try:
            removed = cleanup_expired()
            if removed:
                logger.info("Expiry cleanup removed %s job(s)", removed)
        except Exception:
            logger.exception("Expiry cleanup failed")


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.download_dir.mkdir(parents=True, exist_ok=True)
    if not settings.backend_api_key:
        logger.warning(
            "BACKEND_API_KEY is not set — the API is OPEN to anyone who can "
            "reach it. Set BACKEND_API_KEY and send header X-API-Key, or "
            "keep the backend behind nginx/firewall rules you control."
        )
    if shutil.which("ffmpeg") is None:
        logger.warning("ffmpeg not found in PATH — downloads will fail "
                       "until it is installed (sudo apt install ffmpeg).")
    cleanup_thread = threading.Thread(
        target=_cleanup_loop, name="expiry-cleanup", daemon=True)
    cleanup_thread.start()
    logger.info("Media Explorer Downloader backend v%s ready (download dir: %s)",
                VERSION, settings.download_dir)
    yield
    _cleanup_stop.set()


app = FastAPI(
    title="Media Explorer Downloader API",
    version=VERSION,
    description=(
        "Full-mode backend: queued yt-dlp downloads (144p-1080p MP4 with "
        "ffmpeg merge, MP3 extract) for content you own or are licensed "
        "to download. Public links only — no login/DRM bypass."
    ),
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Accept", "X-API-Key"],
    expose_headers=["Content-Disposition", "Content-Length"],
    allow_credentials=False,
)

_PUBLIC_PATHS = {"/api/health", "/api/docs", "/api/openapi.json", "/", "/docs"}


@app.middleware("http")
async def guard_middleware(request: Request, call_next):
    path = request.url.path
    # File download is a plain <a href> (cannot send headers); the
    # unguessable job id + expiry protect it. OPTIONS = CORS preflight.
    is_file_download = path.startswith("/api/jobs/") and path.endswith("/file")
    if (request.method != "OPTIONS" and path.startswith("/api/")
            and path not in _PUBLIC_PATHS and not is_file_download):
        if settings.backend_api_key:
            supplied = request.headers.get("x-api-key", "")
            if not hmac.compare_digest(supplied, settings.backend_api_key):
                return JSONResponse(
                    status_code=401,
                    content=_error_body(
                        "unauthorized",
                        "Missing or wrong X-API-Key header."),
                )
    # Rate-limit only expensive POSTs: job polling every 1.5s would
    # otherwise burn the whole budget and 429 a healthy download.
    if request.method == "POST" and path in ("/api/info", "/api/jobs"):
        client_ip = request.client.host if request.client else "unknown"
        # Behind nginx, uvicorn --proxy-headers makes client.host real.
        allowed, retry_after = _rate_limiter.check(client_ip)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content=_error_body(
                    "rate_limited",
                    "Too many requests. Please wait a bit and try again."),
                headers={"Retry-After": str(retry_after)},
            )
    return await call_next(request)


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status,
                        content=_error_body(exc.code, exc.message))


@app.exception_handler(RequestValidationError)
async def validation_handler(_request: Request,
                             exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    message = str(first.get("msg") or "Invalid request.").removeprefix(
        "Value error, ")
    return JSONResponse(status_code=422,
                        content=_error_body("validation_error", message))


@app.exception_handler(HTTPException)
async def http_error_handler(_request: Request,
                             exc: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=_error_body("http_error", str(exc.detail)),
    )


# --- Schemas -----------------------------------------------------------------

_QUALITIES = {"best", "1080p", "720p", "480p", "360p", "240p", "144p",
              "audio", "mp3-128", "mp3-192", "mp3-320"}


class InfoRequest(BaseModel):
    url: str = Field(..., max_length=2048,
                     examples=["https://www.youtube.com/watch?v=aqz-KE-bpKQ"])

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return validate_url(value)  # ApiError -> clean JSON via handler


class JobCreateRequest(InfoRequest):
    quality: str = "720"
    format: str = "mp4"
    format_id: Optional[str] = Field(default=None, max_length=100)

    @field_validator("quality", mode="before")
    @classmethod
    def _norm_quality(cls, v: Any) -> str:
        v = str(v).strip().lower()
        if v.isdigit():
            v = v + "p"
        if v not in _QUALITIES:
            raise ValueError(
                "Unsupported quality. Use 144-1080, best, audio or "
                "mp3-128/192/320.")
        return v

    @field_validator("format", mode="before")
    @classmethod
    def _norm_format(cls, v: Any) -> str:
        v = str(v or "mp4").strip().lower()
        if v not in {"mp4", "mp3"}:
            raise ValueError("format must be mp4 or mp3")
        return v

    @field_validator("format_id")
    @classmethod
    def _check_format_id(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not re.fullmatch(r"[\w.\-+]+", v):
            raise ValueError("Invalid format_id.")
        return v


# --- Endpoints -----------------------------------------------------------------


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/api/docs")


@app.get("/docs", include_in_schema=False)
async def docs_redirect() -> RedirectResponse:
    # VPS users naturally open :8000/docs — send them to the real docs.
    return RedirectResponse(url="/api/docs")


@app.get("/api/health", tags=["system"])
async def health() -> dict:
    try:
        yt_dlp = _load_yt_dlp()
        yt_dlp_available = True
        yt_dlp_version = getattr(getattr(yt_dlp, "version", None),
                                 "__version__", None)
    except ApiError:
        yt_dlp_available, yt_dlp_version = False, None
    ffmpeg_available = shutil.which("ffmpeg") is not None
    payload = {
        "status": "ok" if yt_dlp_available else "degraded",
        "mode": "vps-full",
        "version": VERSION,
        "yt_dlp_available": yt_dlp_available,
        "yt_dlp_version": yt_dlp_version,
        "ffmpeg_available": ffmpeg_available,
        "conversion_available": ffmpeg_available,
        "worker_available": True,
        "jobs": store.count(),
        **proxy_pool.status(),
        "endpoints": [
            "GET /api/health", "POST /api/info", "POST /api/jobs",
            "GET /api/jobs", "GET /api/jobs/{id}",
            "GET /api/jobs/{id}/file", "DELETE /api/jobs/{id}",
            "GET /api/docs", "GET /docs",
        ],
        "time": _now().isoformat(),
    }
    if not yt_dlp_available:
        return JSONResponse(status_code=503, content=payload)
    return payload


@app.post("/api/info", tags=["media"])
async def media_info(payload: InfoRequest) -> dict:
    info = await asyncio.to_thread(extract_info, payload.url)
    _check_duration(info)
    return info_payload(payload.url, info)


@app.post("/api/jobs", status_code=202, tags=["jobs"])
async def create_job(payload: JobCreateRequest) -> dict:
    active = sum(1 for j in store.all() if j.status in ACTIVE_STATUSES)
    max_queued = _int_env("MAX_QUEUED_JOBS", 100)
    if active >= settings.max_concurrent_downloads + max_queued:
        raise ApiError(503, "server_busy",
                       "Server is busy with other downloads. "
                       "Please try again in a few minutes.")
    fmt = "mp3" if (payload.format == "mp3"
                    or payload.quality.startswith("mp3")
                    or payload.quality == "audio") else "mp4"
    job = store.create(url=payload.url, quality=payload.quality,
                       format=fmt, format_id=payload.format_id)
    try:
        enqueue_job(job)
    except Exception:
        logger.exception("enqueue failed for job %s", job.id)
        job.status = "error"
        job.error = "Could not start the download. Please try again."
        job.touch()
    return job.to_dict()


@app.get("/api/jobs", tags=["jobs"])
async def list_jobs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: Optional[str] = Query(None),
) -> dict:
    jobs = store.list(limit=limit, offset=offset, status=status)
    return {"jobs": [job.to_dict() for job in jobs], "total": store.count()}


def _get_job_or_404(job_id: str) -> Job:
    job = store.get(job_id)
    if job is None:
        raise ApiError(404, "job_not_found", "Job not found.")
    return job


@app.get("/api/jobs/{job_id}", tags=["jobs"])
async def get_job(job_id: str) -> dict:
    return _get_job_or_404(job_id).to_dict()


@app.get("/api/jobs/{job_id}/file", tags=["jobs"])
async def download_file(job_id: str) -> FileResponse:
    job = _get_job_or_404(job_id)
    if job.status != "done" or not job.file_path:
        raise ApiError(409, "not_ready",
                       f"File is not ready (status: {job.status}).")
    download_root = settings.download_dir.resolve()
    file_path = Path(job.file_path).resolve()
    if download_root not in file_path.parents or not file_path.is_file():
        raise ApiError(404, "file_gone", "File no longer exists on the server.")
    media_type = (mimetypes.guess_type(file_path.name)[0]
                  or "application/octet-stream")
    return FileResponse(file_path, media_type=media_type,
                        filename=job.file_name or file_path.name)


@app.delete("/api/jobs/{job_id}", status_code=204, tags=["jobs"])
async def delete_job(job_id: str) -> None:
    job = _get_job_or_404(job_id)
    job.cancel_event.set()  # worker observes this and stops/discards output
    store.delete(job_id)
    if job.status not in ACTIVE_STATUSES:
        _discard_job_files(job)
    return None


if __name__ == "__main__":
    import uvicorn

    # One process only: in-memory job store + thread-pool queue.
    uvicorn.run(app, host=settings.host, port=settings.port, workers=1)
