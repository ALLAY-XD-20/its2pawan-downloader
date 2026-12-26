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

def test_multi_source_urls_strict(lite, monkeypatch):
    monkeypatch.delenv("PROXY_LIST_URLS", raising=False)
    monkeypatch.delenv("PROXY_LIST_URL", raising=False)
    urls = lite._proxy_list_urls()
    assert len(urls) >= 6
    assert all(u.startswith("https://raw.githubusercontent.com/") for u in urls)
    monkeypatch.setenv("PROXY_LIST_URLS", "https://evil.example.com/x.txt,https://raw.githubusercontent.com/a/b/main/http.txt,http://raw.githubusercontent.com/a/b/main/http.txt")
    assert lite._proxy_list_urls() == ["https://raw.githubusercontent.com/a/b/main/http.txt"]

def test_fastest_first_and_scoring(lite, monkeypatch):
    monkeypatch.setenv("USE_PROXY_ROTATION", "1")
    pool = lite._ProxyPool()
    pool._proxies = ["http://1.2.3.4:8080", "http://5.6.7.8:8080", "http://9.9.9.9:8080"]
    import time as _t; pool._fetched_at = _t.time()
    pool._record("http://1.2.3.4:8080", latency_ms=900)
    pool._record("http://5.6.7.8:8080", latency_ms=120)
    pool._record("http://9.9.9.9:8080", latency_ms=400)
    assert pool.next_proxy() in {"http://5.6.7.8:8080","http://9.9.9.9:8080","http://1.2.3.4:8080"}  # top-5 fastest random
    pool.mark_good("http://5.6.7.8:8080")
    assert pool._scores["http://5.6.7.8:8080"]["ok"] == 1
    pool.mark_bad("http://5.6.7.8:8080")
    assert pool.next_proxy() != "http://5.6.7.8:8080"  # cooldown skipped
    st = pool.status()
    assert st["proxy_sources"] >= 6 and st["proxy_live_checked"] == 3
    assert st["proxy_fastest_ms"] == 120 and st["proxy_auto_refresh_seconds"] == 900
    assert "1.2.3.4" not in str(st)  # no IP leak

def test_merge_dedupe_sources(lite, monkeypatch):
    pool = lite._ProxyPool()
    data = {"a": ["http://1.2.3.4:8080", "http://5.6.7.8:8080"],
            "b": ["http://5.6.7.8:8080", "http://9.9.9.9:8080"]}
    monkeypatch.setattr(lite, "_proxy_list_urls", lambda: ["a", "b"])
    monkeypatch.setattr(pool, "_fetch_one", lambda u: data[u])
    merged = pool._fetch_remote()
    assert sorted(merged) == sorted(["http://1.2.3.4:8080", "http://5.6.7.8:8080", "http://9.9.9.9:8080"])
    assert pool._sources_ok == 2
