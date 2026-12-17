"""Ausgelieferte Seiten, Verwaltungsoberfläche und Player-Skript."""

from fastapi.testclient import TestClient

from open_signage.main import app
from open_signage.version import __version__

from helpers import PROJECT_ROOT


ADMIN_SCRIPTS = ("core", "content", "library", "playlists", "live", "forwarding", "display", "system", "users", "session")


def admin_scripts() -> str:
    return "\n".join(
        (PROJECT_ROOT / f"src/open_signage/static/admin/{module}.js").read_text(encoding="utf-8")
        for module in ADMIN_SCRIPTS
    )


def test_html_pages_version_static_assets_and_disable_document_cache():
    with TestClient(app) as client:
        admin = client.get("/")
        player = client.get("/player")
    assert admin.headers["cache-control"] == "no-store"
    assert player.headers["cache-control"] == "no-store"
    assert f"/static/style.css?v={__version__}" in admin.text
    for module in ADMIN_SCRIPTS:
        assert f"/static/admin/{module}.js?v={__version__}" in admin.text
    assert f"/static/player.js?v={__version__}" in player.text


def test_admin_contains_system_navigation_and_update_controls():
    admin = (PROJECT_ROOT / "src/open_signage/static/admin.html").read_text(
        encoding="utf-8"
    )

    assert 'data-page="system-page"' in admin
    assert 'data-page="settings-page"' in admin
    assert 'id="settings-content"' in admin
    assert '<h2 class="page-title">System</h2>' in admin
    assert 'id="wlan-info"' in admin
    assert 'id="ethernet-info"' in admin
    assert 'class="network-overview"' in admin
    assert 'id="system-update"' in admin
    assert 'id="login-form"' in admin
    assert 'id="screen-settings-form"' in admin
    assert 'id="application-update"' in admin
    assert 'id="login-screen"' in admin
    assert 'id="admin-app" hidden' in admin
    assert 'id="logout"' in admin
    assert 'data-page="library-page"' in admin
    assert 'id="media-library"' in admin
    assert 'id="text-library-image"' in admin
    assert 'name="shadow_intensity"' in admin
    assert 'id="playlist-select"' in admin
    assert 'id="playlist-create"' in admin
    assert 'id="library-search"' in admin
    assert 'id="library-bulk-add"' in admin
    assert 'id="monitoring-summary"' in admin
    assert 'data-page="displays-page"' in admin
    session_js = (PROJECT_ROOT / "src/open_signage/static/admin/session.js").read_text(encoding="utf-8")
    # Im Display-Modus darf ein erneutes applyDeviceMode("display") die Seite nicht zurücksetzen.
    assert "else if (wasDisplay && !displayMode)" in session_js
    displays_page = admin.split('id="displays-page"', 1)[1].split('id="settings-page"', 1)[0]
    assert 'id="display-overview"' in displays_page
    assert 'id="display-overview"' not in admin.split('id="system-page"', 1)[1]
    assert 'id="monitoring-refresh"' in admin
    assert 'id="display-control-form"' in admin
    assert 'name="resolution_mode"' in admin
    assert 'id="display-resolution-status"' in admin
    assert 'name="transition_ms"' in admin
    assert 'id="live-obs-guide"' in admin
    player_html = (PROJECT_ROOT / "src/open_signage/static/player.html").read_text(encoding="utf-8")
    assert 'id="player-pair-form"' in player_html
    assert 'name="password"' in player_html

    admin_script = admin_scripts()
    assert "function organizeAdministrationPages()" in admin_script
    assert "async function openSettingsPage()" in admin_script
    assert 'id="admin-clock"' in admin
    assert 'data-display-action="on"' in admin
    assert 'data-display-action="off"' in admin
    assert 'id="add-content-type"' in admin
    assert 'video/mp4,video/webm' in admin
    admin_js = admin_scripts()
    assert "preview.poster = item.thumbnail_source" in admin_js
    assert "Optimal konvertieren" in admin_js
    assert admin.count('class="card update-card collapsible-card"') == 2
    assert 'class="card system-overview collapsible-card"' in admin
    assert 'value="12"' in admin


def test_player_skips_unknown_content_kinds():
    player = (PROJECT_ROOT / "src/open_signage/static/player.js").read_text(encoding="utf-8")
    assert "Unbekannter Inhaltstyp" in player


def test_player_and_admin_share_the_whep_client():
    whep = (PROJECT_ROOT / "src/open_signage/static/whep.js").read_text(encoding="utf-8")
    assert "function connectLive(" in whep and "playerToken" not in whep
    player_html = (PROJECT_ROOT / "src/open_signage/static/player.html").read_text(encoding="utf-8")
    admin_html = (PROJECT_ROOT / "src/open_signage/static/admin.html").read_text(encoding="utf-8")
    for html, script in ((player_html, "/static/player.js"), (admin_html, "/static/admin/live.js")):
        assert html.index("/static/whep.js") < html.index(script)
    assert "function connectLive(" not in (PROJECT_ROOT / "src/open_signage/static/player.js").read_text(encoding="utf-8")
    assert 'id="live-preview-toggle"' in admin_html and 'id="live-preview-video"' in admin_html
    assert "connectLive(" in admin_scripts()



def test_forwarding_page_is_wired_into_admin():
    admin_html = (PROJECT_ROOT / "src/open_signage/static/admin.html").read_text(encoding="utf-8")
    assert 'data-page="forwarding-page"' in admin_html and 'id="forwarding-page"' in admin_html
    assert 'id="forwarding-dialog"' in admin_html and 'name="audio_mode"' in admin_html
    scripts = admin_scripts()
    assert "async function loadForwarding()" in scripts
    assert 'data-page="forwarding-page"' in scripts and "/api/forwarding/test" in scripts



def test_player_reloads_once_when_server_version_changes():
    player_html = (PROJECT_ROOT / "src/open_signage/static/player.html").read_text(encoding="utf-8")
    assert '<meta name="open-signage-version" content="@@VERSION@@">' in player_html
    player = (PROJECT_ROOT / "src/open_signage/static/player.js").read_text(encoding="utf-8")
    reload_function = player[player.index("function reloadForNewVersion("):player.index("async function refreshPlayerConfig()")]
    assert "liveTakeoverActive" in reload_function and "sessionStorage" in reload_function
    assert "window.location.reload()" in reload_function
    assert "reloadForNewVersion(config.version)" in player


def test_player_never_waits_forever_for_the_next_slide():
    player = (PROJECT_ROOT / "src/open_signage/static/player.js").read_text(encoding="utf-8")
    # image.decode() und andere Vorbereitungen sind zeitlich begrenzt …
    assert "withTimeout(ready, READY_TIMEOUT_MS)" in player
    assert "withTimeout(image.decode?.(), DECODE_TIMEOUT_MS)" in player
    assert "withTimeout(element.decode?.(), DECODE_TIMEOUT_MS)" in player
    assert ".decode?.().catch(" not in player
    # … und ein Wächter schaltet weiter, falls eine Folie dennoch hängen bleibt.
    assert "window.setInterval(checkStalledPlayback, 5000)" in player
    assert "lastAdvanceAt = Date.now();\n  if (liveTakeoverActive) return;" in player


def test_admin_keeps_the_open_page_across_reloads():
    session = (PROJECT_ROOT / "src/open_signage/static/admin/session.js").read_text(encoding="utf-8")
    assert 'window.history.replaceState(null, "", `#${button.dataset.page.replace(/-page$/, "")}`)' in session
    show_application = session[session.index("function showApplication"):session.index("function applyDeviceMode")]
    # Erst nach dem Gerätemodus wiederherstellen, damit ausgeblendete Seiten nicht geöffnet werden.
    assert show_application.index("applyDeviceMode(") < show_application.index("restorePageFromHash();")
    assert "!button.hidden && button.offsetParent !== null" in session


def test_player_and_admin_contain_synchronized_playback():
    player = (PROJECT_ROOT / "src/open_signage/static/player.js").read_text(encoding="utf-8")
    admin = (PROJECT_ROOT / "src/open_signage/static/admin.html").read_text(encoding="utf-8")
    assert "function syncPosition(" in player and "function syncStep(" in player
    assert "boundary >= config.epoch" in player   # zum Startzeitpunkt beginnt die erste Folie
    assert admin.count("data-sync-restart") == 2
    assert "togglePlaylistSync" in admin_scripts()
