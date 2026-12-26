"""Lite (Vercel) proxy rotation: parse, blocked retry, health (no network)."""
from __future__ import annotations
import importlib.util
from pathlib import Path
import pytest
ROOT = Path(__file__).resolve().parent.parent

def load(rel, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m

@pytest.fixture(params=["api/lite/info.py", "api/lite/download.py",
                        "lite-api/info.py", "lite-api/download.py"])
def lite(request):
    return load(request.param, "lite_" + request.param.replace("/", "_"))

def test_parse_strict_public_only(lite):
    assert lite.parse_proxy_line("1.2.3.4:22") is None  # sensitive port
    assert lite.parse_proxy_line("5.83.134.130:8080") is None  # own VPS
    assert lite.parse_proxy_line("1.2.3.4:8080") == "http://1.2.3.4:8080"
    for bad in ("http://user:pass@1.2.3.4:8080", "socks5://1.2.3.4:1080",
                "https://1.2.3.4:8080", "proxy.example.com:8080",
                "127.0.0.1:8080", "10.0.0.1:8080", "192.168.1.1:3128",
                "169.254.1.1:8080", "100.64.0.1:8080", "192.0.2.1:8080",
                "1.2.3.4:0", "1.2.3.4:99999", "junk", ""):
        assert lite.parse_proxy_line(bad) is None, bad
    assert lite.parse_proxy_list("1.2.3.4:8080\n1.2.3.4:8080\n10.0.0.1:80\n") == ["http://1.2.3.4:8080"]

def test_lite_proxy_default_on_and_capped(lite, monkeypatch):
    monkeypatch.delenv("USE_PROXY_ROTATION", raising=False)
    assert lite._proxy_enabled() is True
    monkeypatch.setenv("USE_PROXY_ROTATION", "0")
    assert lite._proxy_enabled() is False
    monkeypatch.setenv("USE_PROXY_ROTATION", "garbage")
    assert lite._proxy_enabled() is False  # fail-closed
    monkeypatch.setenv("PROXY_MAX_RETRIES", "99")
    assert lite._proxy_max_retries() == 5

def test_extract_rotates_proxy_after_youtube_block(lite, monkeypatch):
    monkeypatch.setenv("USE_PROXY_ROTATION", "1")
    calls = []
    def fake(url, client=None, proxy=None):
        calls.append((client, proxy))
        if proxy is None: raise Exception("Sign in to confirm you're not a bot")
        return {"id": "ok"}
    monkeypatch.setattr(lite, "_extract_once", fake)
    monkeypatch.setattr(lite.proxy_pool, "next_proxy", lambda exclude=None: "http://1.2.3.4:8080")
    assert lite._extract("https://www.youtube.com/watch?v=x") == {"id": "ok"}
    assert calls[-1] == ("default", "http://1.2.3.4:8080")
    assert all(p is None for _, p in calls[:-1]) and len(calls) == 4  # 3 direct + 1 proxy

def test_no_proxy_on_terminal_or_disabled(lite, monkeypatch):
    monkeypatch.setenv("USE_PROXY_ROTATION", "1")
    monkeypatch.setattr(lite, "_extract_once",
        lambda url, client=None, proxy=None: (_ for _ in ()).throw(Exception("This is a private video")))
    called = []
    monkeypatch.setattr(lite.proxy_pool, "next_proxy", lambda exclude=None: called.append(1))
    with pytest.raises(Exception, match="private"):
        lite._extract("https://www.youtube.com/watch?v=x")
    assert called == []

def test_proxy_error_clean_no_ip_leak(lite):
    err = lite.map_extract_error(Exception("Unable to connect to proxy 1.2.3.4"), "https://youtu.be/x")
    assert err.code == "proxy_unavailable" and "1.2.3.4" not in err.message

def test_health_reports_proxy():
    for rel in ("api/lite/health.py", "lite-api/health.py"):
        payload = load(rel, "h_" + rel.replace("/", "_")).health_payload()
        assert payload["proxy_rotation_enabled"] is True
        assert payload["proxy_max_retries"] == 3
