"""Frontend API-base contract: built-in /api only, no settings panel.

The page must always call the same-origin ``/api`` (routed to the
backend at deploy time, e.g. the vercel.json rewrite). There is no
in-page API settings panel and no per-user, browser-stored API-base
override; the backend is installed first on a VPS/Windows and the
deployment proxy points at it.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _read(*parts: str) -> str:
    return FRONTEND.joinpath(*parts).read_text(encoding="utf-8")


def test_no_api_settings_panel_in_frontend():
    index = _read("index.html")
    app = _read("assets", "js", "app.js")
    for marker in (
        "settingsPanel",
        "settingsToggle",
        "settingsClose",
        "settingsForm",
        "apiBaseInput",
        "apiBaseReset",
        "apiBaseCurrent",
        "API settings",
    ):
        assert marker not in index, f"settings-panel marker in index.html: {marker}"
        assert marker not in app, f"settings-panel marker in app.js: {marker}"


def test_no_localstorage_api_base_override():
    app = _read("assets", "js", "app.js")
    # History/jobs may use localStorage; an API-base override may not.
    assert "LS_API_BASE" not in app
    assert not re.search(r"localStorage\.(?:get|set|remove)Item\([^)]*api", app, re.I)
    assert "getApiBase" not in app
    assert "normalizeApiBase" not in app


def test_frontend_uses_builtin_same_origin_api():
    app = _read("assets", "js", "app.js")
    assert 'var API_BASE = "/api";' in app
    # Requests are built from that built-in base, not a configured URL.
    assert "API_BASE + path" in app
    # No absolute API URL is baked into the page script.
    assert not re.search(r"https?://[^\s\"']+/api\b", app)
