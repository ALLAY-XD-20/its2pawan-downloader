"""Unit tests for app.security.validate_url (allowlist + SSRF guard).

Pure functions, no HTTP, no network. These complement the API-level block
tests in test_api_contract.py by pinning the exact allow/block decisions.
"""

from __future__ import annotations

import pytest

ALLOWED_URLS = [
    "https://www.youtube.com/watch?v=mock123",
    "https://youtube.com/watch?v=mock123",
    "https://m.youtube.com/watch?v=mock123",
    "https://music.youtube.com/watch?v=mock123",
    "https://youtu.be/mock123",
    "https://www.instagram.com/reel/mock123/",
    "https://www.facebook.com/watch/?v=123",
    "https://fb.watch/mock123/",
    "https://www.tiktok.com/@user/video/123",
    "https://x.com/user/status/123",
    "https://twitter.com/user/status/123",
    "https://vimeo.com/123456",
    "https://www.dailymotion.com/video/mock123",
    "https://www.twitch.tv/videos/123",
    "https://www.reddit.com/r/videos/comments/mock123/title/",
    "http://www.youtube.com/watch?v=mock123",
    "https://www.youtube.com:443/watch?v=mock123",
]

BLOCKED_URLS = [
    "",
    "   ",
    "not-a-url",
    "https://example.com/video",
    "https://youtube.com.evil.com/watch?v=mock123",
    "https://evil-youtube.com/watch?v=mock123",
    "http://localhost/admin",
    "http://localhost:8000/admin",
    "http://127.0.0.1/admin",
    "http://[::1]/admin",
    "http://10.1.2.3/",
    "http://172.31.255.255/",
    "http://192.168.0.1/",
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0/admin",
    "http://service.internal/",
    "http://nas.local/",
    "https://user:pass@www.youtube.com/watch?v=mock123",
    "https://www.youtube.com:22/watch?v=mock123",
    "file:///etc/passwd",
    "data:text/html;base64,SGVsbG8=",
]


@pytest.mark.parametrize("url", ALLOWED_URLS)
def test_validate_url_allows_supported_sites(security_module, url):
    assert security_module.validate_url(url) == url


@pytest.mark.parametrize("url", BLOCKED_URLS)
def test_validate_url_blocks_unsupported_and_ssrf(security_module, url):
    with pytest.raises(Exception):
        security_module.validate_url(url)


def test_validate_url_rejects_overlong_url(security_module):
    long_url = "https://www.youtube.com/watch?v=" + "a" * 3000
    with pytest.raises(Exception):
        security_module.validate_url(long_url)
