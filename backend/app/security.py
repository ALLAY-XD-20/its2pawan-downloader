"""URL allowlist, SSRF guards and a basic in-memory rate limiter."""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

# Only these registrable domains (and their subdomains) may be fetched.
ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "youtube.com",
        "youtu.be",
        "instagram.com",
        "facebook.com",
        "fb.watch",
        "tiktok.com",
        "x.com",
        "twitter.com",
        "vimeo.com",
        "dailymotion.com",
        "twitch.tv",
        "reddit.com",
    }
)

_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".home", ".lan")


class URLValidationError(ValueError):
    """Raised when a submitted URL is not allowed."""


def _is_private_or_reserved(host: str) -> bool:
    """True for localhost names and non-public IP literals."""
    if host in {"localhost", "broadcasthost"} or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False  # a DNS name, checked against the allowlist instead
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_url(url: str) -> str:
    """Validate a user-submitted media URL and return it unchanged.

    Rules: http/https only, no embedded credentials, standard ports only,
    no localhost/private/reserved hosts, host must be on the allowlist.
    Raises URLValidationError with a user-safe message otherwise.
    """
    if not isinstance(url, str) or not url.strip():
        raise URLValidationError("URL is required.")
    url = url.strip()
    if len(url) > 2048:
        raise URLValidationError("URL is too long.")

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise URLValidationError("Only http and https URLs are supported.")
    if parsed.username or parsed.password:
        raise URLValidationError("URLs with embedded credentials are not allowed.")
    if parsed.port is not None and parsed.port not in {80, 443}:
        raise URLValidationError("Only standard web ports (80/443) are allowed.")

    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise URLValidationError("URL has no host.")
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        raise URLValidationError("URL host is invalid.") from None

    if _is_private_or_reserved(host):
        raise URLValidationError("Local and private network URLs are blocked.")

    if not any(host == domain or host.endswith("." + domain) for domain in ALLOWED_DOMAINS):
        raise URLValidationError(
            "Unsupported site. Supported: YouTube, Instagram, Facebook, "
            "TikTok, X/Twitter, Vimeo, Dailymotion, Twitch and Reddit."
        )
    return url


class RateLimiter:
    """Fixed-window, per-key (client IP) in-memory rate limiter.

    Single-process only; use Redis/a gateway limiter for multi-worker deploys.
    """

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = max(1, limit)
        self.window = max(1, window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, int]:
        """Record a hit. Returns (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(1, int(bucket[0] + self.window - now) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0
