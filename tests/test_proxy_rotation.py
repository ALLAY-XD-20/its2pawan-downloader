"""Proxy rotation: parsing, opt-in gate, blocked-IP retry (no network)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import backend  # noqa: E402


def test_parse_proxy_line_accepts_public_http_only():
    assert backend.parse_proxy_line("1.2.3.4:8080") == "http://1.2.3.4:8080"
    assert backend.parse_proxy_line("http://8.8.8.8:3128") == "http://8.8.8.8:3128"
    # Credentials, other schemes, hostnames, paths: rejected.
    assert backend.parse_proxy_line("http://user:pass@1.2.3.4:8080") is None
    assert backend.parse_proxy_line("socks5://1.2.3.4:1080") is None
    assert backend.parse_proxy_line("https://1.2.3.4:8080") is None
    assert backend.parse_proxy_line("proxy.example.com:8080") is None
    assert backend.parse_proxy_line("1.2.3.4:8080/path") is None
    assert backend.parse_proxy_line("junk") is None
    assert backend.parse_proxy_line("") is None


def test_parse_proxy_line_rejects_private_and_bad_ports():
    for line in ("127.0.0.1:8080", "10.0.0.1:8080", "192.168.1.1:3128",
                 "169.254.1.1:8080", "0.0.0.0:8080", "100.64.0.1:8080",
                 "192.0.2.1:8080", "198.51.100.1:8080", "203.0.113.1:8080", "1.2.3.4:0",
                 "1.2.3.4:99999", "999.1.1.1:8080"):
        assert backend.parse_proxy_line(line) is None, line


def test_parse_proxy_list_dedupes_and_filters():
    text = "1.2.3.4:8080\n1.2.3.4:8080\n10.0.0.1:80\n5.6.7.8:3128\n\n"
    assert backend.parse_proxy_list(text) == [
        "http://1.2.3.4:8080", "http://5.6.7.8:3128"]


def test_proxy_rotation_off_by_default(monkeypatch):
    monkeypatch.delenv("USE_PROXY_ROTATION", raising=False)
    assert backend.Settings().use_proxy_rotation is False
    monkeypatch.setenv("USE_PROXY_ROTATION", "1")
    assert backend.Settings().use_proxy_rotation is True
    monkeypatch.setenv("PROXY_MAX_RETRIES", "99")
    assert backend.Settings().proxy_max_retries == 5  # capped


def test_base_opts_proxy_only_when_given():
    assert backend._base_opts()["proxy"] == ""  # env proxy pin
    opts = backend._base_opts(proxy="http://1.2.3.4:8080")
    assert opts["proxy"] == "http://1.2.3.4:8080"


def test_extract_rotates_proxy_after_block(monkeypatch):
    calls = []

    def fake_extract(url, client=None, proxy=None):
        calls.append((client, proxy))
        if proxy is None:
            raise Exception("Sign in to confirm you're not a bot")
        return {"title": "ok", "formats": []}

    monkeypatch.setattr(backend, "_extract_once", fake_extract)
    monkeypatch.setattr(backend.settings, "use_proxy_rotation", True)
    monkeypatch.setattr(backend.settings, "proxy_max_retries", 3)
    monkeypatch.setattr(backend.proxy_pool, "next_proxy",
                        lambda exclude=None: "http://1.2.3.4:8080")
    info = backend.extract_info("https://www.youtube.com/watch?v=x")
    assert info["title"] == "ok"
    # Direct clients first, then exactly one proxy attempt.
    assert calls[-1] == ("default", "http://1.2.3.4:8080")
    assert all(proxy is None for _, proxy in calls[:-1])


def test_extract_no_proxy_when_disabled(monkeypatch):
    def fake_extract(url, client=None, proxy=None):
        raise Exception("Sign in to confirm you're not a bot")

    monkeypatch.setattr(backend, "_extract_once", fake_extract)
    monkeypatch.setattr(backend.settings, "use_proxy_rotation", False)
    try:
        backend.extract_info("https://www.youtube.com/watch?v=x")
        raise AssertionError("should have raised")
    except backend.ApiError as exc:
        assert exc.code == "platform_blocked"


def test_proxy_error_classification():
    exc = backend.map_extract_error(
        Exception("Unable to connect to proxy"), "https://youtu.be/x")
    assert exc.code == "proxy_unavailable"
    # Proxy address/credentials never leak into the message.
    assert "proxy" not in exc.message.lower() or "route" in exc.message


def test_health_status_counts_only_no_ips():
    status = backend.proxy_pool.status()
    assert set(status) == {"proxy_rotation_enabled", "proxy_pool_size",
                           "proxy_sources", "proxy_sources_ok",
                           "proxy_live_checked", "proxy_fastest_ms",
                           "proxy_auto_refresh_seconds", "proxy_max_retries"}
    assert status["proxy_sources"] >= 6
    assert status["proxy_auto_refresh_seconds"] >= 300
