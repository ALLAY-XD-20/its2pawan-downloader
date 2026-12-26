"""Frontend API-base contract: built-in /api default + personal menu.

Normal users change nothing: the page calls the same-origin ``/api``
(routed to the backend at deploy time, e.g. the vercel.json rewrite).
A user running their own backend taps the small settings (gear)
button, opens the personal menu and saves their own API base URL
(browser localStorage only, health-checked before saving). Reset
returns to the built-in ``/api``. There is no big settings panel on
the homepage.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"


def _read(*parts: str) -> str:
    return FRONTEND.joinpath(*parts).read_text(encoding="utf-8")


def test_small_settings_button_opens_personal_menu():
    index = _read("index.html")
    # Small gear button in the header, not a big homepage panel.
    assert 'id="settingsBtn"' in index
    assert 'aria-label="Settings' in index
    assert 'aria-haspopup="dialog"' in index
    assert 'aria-controls="personalMenu"' in index
    # Personal menu modal with own-API form.
    for marker in (
        'id="personalMenu"',
        'role="dialog"',
        'aria-modal="true"',
        'id="personalMenuClose"',
        'id="personalApiForm"',
        'id="personalApiInput"',
        'id="personalApiSave"',
        'id="personalApiReset"',
        'id="personalApiCurrent"',
        "Reset to built-in",
    ):
        assert marker in index, f"personal-menu marker missing: {marker}"
    # The old big panel stays gone.
    for marker in ("settingsPanel", "settingsToggle", "apiBaseInput"):
        assert marker not in index


def test_personal_menu_close_and_focus_behaviour():
    app = _read("assets", "js", "app.js")
    assert "openPersonalMenu" in app
    assert "closePersonalMenu" in app
    assert '"Escape"' in app
    assert "event.target === els.personalMenu" in app  # outside click
    assert '"Tab"' in app  # basic focus trap
    assert "lastFocusedBeforeMenu" in app  # focus returns to the gear


def test_own_api_saved_in_localstorage_with_validation():
    app = _read("assets", "js", "app.js")
    assert 'var LS_API_BASE = "media_explorer_api_base";' in app
    assert "localStorage.setItem(LS_API_BASE" in app
    assert "localStorage.removeItem(LS_API_BASE" in app
    assert "normalizeApiBase" in app
    assert "getApiBase" in app
    # URL must end in /api, http/https only, mixed-content guard.
    assert r"/\/api$/" in app
    assert 'parsed.protocol !== "http:"' in app
    assert "127" in app  # localhost http exception
    # Health-check before saving; failure keeps the working API.
    assert "testApiBase(result.base)" in app
    assert 'base + "/health"' in app
    assert "Reset to built-in" in app  # error path offers the way back


def test_default_is_builtin_same_origin_api():
    app = _read("assets", "js", "app.js")
    assert 'var BUILTIN_API_BASE = "/api";' in app
    assert 'var LITE_API_BASE = "/api/lite";' in app
    assert "loadServerMode(CUSTOM_API_BASE)" in app
    assert 'return customBase ? "custom" : "full";' in app  # default Full
    # Requests are built from the active base.
    assert "API_BASE + path" in app
    # No real absolute API URL is baked into the page script (the
    # example.com / 127.0.0.1 strings in hints and errors are fine).
    baked = [
        url
        for url in re.findall(r"https?://[^\s\"']+/api\b", app)
        if "example.com" not in url and "127.0.0.1" not in url
    ]
    assert baked == []


def test_docs_mention_personal_menu_and_backend_install():
    docs = _read("api-docs.html")
    assert "personal menu" in docs
    assert "Save API" in docs
    assert "Reset to built-in" in docs
    # Backend-first install guide stays (VPS + Windows).
    assert "install the backend first" in docs
    assert "VPS / Linux" in docs
    assert "Windows" in docs


def test_asset_version_bumped():
    index = _read("index.html")
    versions = set(re.findall(r"\?v=([0-9-]+)", index))
    assert versions == {"20261226-11"}


def test_server_mode_selector_system_core_lite_only():
    index = _read("index.html")
    for mode in ("full", "lite"):
        assert f'data-server-mode="{mode}"' in index
    # No Custom selector button: custom API lives in the top settings gear.
    assert 'data-server-mode="custom"' not in index
    assert ">System Core</button>" in index
    assert "Full VPS" not in index
    assert 'id="serverModeHint"' in index
    app = _read("assets", "js", "app.js")
    assert 'var LS_SERVER_MODE = "media_explorer_server_mode";' in app
    assert "applyServerMode" in app
    assert "onModeButtonClick" in app
    # Status pill reads "Download server online hai (System Core mode)".
    assert '"System Core"' in app
    assert "Full VPS" not in app
    # Gear settings still activates the custom API internally.
    assert 'applyServerMode("custom"' in app


def test_lite_health_check_not_stuck_on_checking():
    app = _read("assets", "js", "app.js")
    # Lite health hits /api/lite/health (LITE_API_BASE + "/health").
    assert 'var LITE_API_BASE = "/api/lite";' in app
    # Short Lite timeout + one cold-start retry, timer armed until the
    # body is parsed, and stale checks cannot overwrite the pill.
    assert 'modeAtStart === "lite" ? 8000 : 15000' in app
    assert "healthSeq" in app
    assert "isStale()" in app
    assert 'modeAtStart === "lite" && attempt === 0' in app
    # Lite mode is trusted even if the payload mode field is missing,
    # so worker_available=false does not mark Lite offline.
    assert 'modeAtStart === "lite" ||' in app


def test_lite_fetch_auto_fallback_system_core():
    app = _read("assets", "js", "app.js")
    assert 'SERVER_MODE !== "lite"' in app
    assert "Lite fail ho gaya, System Core use ho raha hai." in app
    assert "base: BUILTIN_API_BASE" in app
    assert 'applyServerMode("full")' in app


def test_logo_favicon_og_branding_assets():
    import json
    import struct

    index = _read("index.html")
    docs = _read("api-docs.html")
    for marker in (
        'href="/assets/favicon.svg"',
        'href="/assets/icon-192.png"',
        'href="/assets/apple-touch-icon.png"',
        'href="/site.webmanifest"',
        'content="https://its2pawan-downloader.vercel.app/assets/og-cover.png"',
        'property="og:image:width" content="1200"',
        'property="og:image:height" content="630"',
    ):
        assert marker in index, marker
    assert "/assets/og-cover.png" in docs
    assert "twitter:card" in docs
    # Header + footer + docs use the M/download-arrow mark, not the old glyph.
    assert index.count("M14 42V14l18 16 18-16v28") == 2
    assert docs.count("M14 42V14l18 16 18-16v28") == 1
    for name in ("logo.svg", "logo-mark.svg", "favicon.svg", "og-cover.svg"):
        svg = _read("assets", name)
        assert "#050505" in svg and "#ffffff" in svg
        assert "M14 42V14l18 16 18-16v28" in svg
    def png_size(name):
        data = (FRONTEND / "assets" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        return struct.unpack(">II", data[16:24])
    assert png_size("og-cover.png") == (1200, 630)
    assert png_size("icon-192.png") == (192, 192)
    assert png_size("icon-512.png") == (512, 512)
    assert png_size("apple-touch-icon.png") == (180, 180)
    manifest = json.loads(_read("site.webmanifest"))
    assert manifest["name"] == "Media Explorer Downloader"
    assert manifest["theme_color"] == "#050505"
    assert {"192x192", "512x512"} <= {icon["sizes"] for icon in manifest["icons"]}
