"""Benutzerkonten, Rollen und Migration vom früheren Einzelpasswort."""

import hashlib
import importlib
import pkgutil
import sqlite3
from pathlib import Path

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import open_signage.routes as route_package
from open_signage.accounts import hash_password
from open_signage.auth import require_system_login
from open_signage.permissions import required_role
from open_signage.main import app


# Jede geschützte Route mit der Rolle, die sie verlangt. Eine neue Route ohne Eintrag
# lässt test_every_protected_route_has_a_role scheitern: Rolle bewusst festlegen.
EXPECTED_ROLES = {
    ("GET", "/api/announcement"): "viewer",
    ("PUT", "/api/announcement"): "editor",
    ("DELETE", "/api/announcement"): "editor",
    ("GET", "/api/overlay"): "viewer",
    ("PUT", "/api/overlay"): "editor",
    ("GET", "/api/content"): "viewer",
    ("POST", "/api/content/upload"): "editor",
    ("POST", "/api/content/text"): "editor",
    ("POST", "/api/content/{content_id}/text"): "editor",
    ("POST", "/api/content/website"): "editor",
    ("POST", "/api/content/stream"): "editor",
    ("POST", "/api/content/live"): "editor",
    ("PATCH", "/api/content/{content_id}"): "editor",
    ("DELETE", "/api/content/{content_id}"): "editor",
    ("GET", "/api/forwarding"): "admin",
    ("POST", "/api/forwarding/targets"): "admin",
    ("PUT", "/api/forwarding/targets/{target_id}"): "admin",
    ("DELETE", "/api/forwarding/targets/{target_id}"): "admin",
    ("POST", "/api/forwarding/targets/{target_id}/restart"): "admin",
    ("GET", "/api/forwarding/targets/{target_id}/log"): "admin",
    ("POST", "/api/forwarding/test"): "admin",
    ("GET", "/api/live"): "viewer",
    ("POST", "/api/live/takeover"): "editor",
    ("PUT", "/api/live/schedule"): "editor",
    ("POST", "/api/live/password"): "admin",
    ("POST", "/api/live/setup"): "admin",
    ("GET", "/api/media-library"): "viewer",
    ("POST", "/api/media-library"): "editor",
    ("GET", "/api/media-library/{media_id}/download"): "viewer",
    ("PATCH", "/api/media-library/{media_id}"): "editor",
    ("POST", "/api/media-library/{media_id}/replace"): "editor",
    ("POST", "/api/media-library/bulk-playlist"): "editor",
    ("POST", "/api/media-library/{media_id}/transcode"): "editor",
    ("GET", "/api/conversions/{job_id}"): "viewer",
    ("POST", "/api/media-library/{media_id}/edit-image"): "editor",
    ("POST", "/api/media-library/{media_id}/playlist"): "editor",
    ("DELETE", "/api/media-library/{media_id}"): "editor",
    ("GET", "/api/playlists"): "viewer",
    ("PATCH", "/api/playlists/{playlist_id}/schedule"): "editor",
    ("PATCH", "/api/playlists/{playlist_id}/sync"): "editor",
    ("POST", "/api/playlists/sync/restart"): "editor",
    ("POST", "/api/playlists"): "editor",
    ("POST", "/api/playlists/{playlist_id}/activate"): "editor",
    ("DELETE", "/api/playlists/{playlist_id}"): "editor",
    ("GET", "/api/playlists/{playlist_id}/export"): "viewer",
    ("POST", "/api/playlists/import"): "editor",
    ("GET", "/api/recordings"): "viewer",
    ("PUT", "/api/recordings/settings"): "admin",
    ("GET", "/api/recordings/{name}/download"): "viewer",
    ("POST", "/api/recordings/{name}/convert"): "editor",
    ("DELETE", "/api/recordings/{name}"): "editor",
    ("PATCH", "/api/system/settings"): "admin",
    ("POST", "/api/system/password"): "viewer",
    ("GET", "/api/system/storage"): "viewer",
    ("GET", "/api/system/backups"): "admin",
    ("POST", "/api/system/backups"): "admin",
    ("GET", "/api/system/backups/{filename}"): "admin",
    ("POST", "/api/system/backups/restore"): "admin",
    ("POST", "/api/system/storage/cleanup"): "admin",
    ("POST", "/api/system/storage/orphans/cleanup"): "admin",
    ("GET", "/api/system/monitoring"): "viewer",
    ("GET", "/api/system/displays"): "viewer",
    ("GET", "/api/system/displays/{device_id}/screenshot"): "viewer",
    ("DELETE", "/api/system/displays/{device_id}"): "admin",
    ("PUT", "/api/system/displays/{device_id}/playlist"): "editor",
    ("POST", "/api/system/displays/command"): "admin",
    ("GET", "/api/system/info"): "viewer",
    ("GET", "/api/system/security-status"): "admin",
    ("GET", "/api/system/update"): "admin",
    ("POST", "/api/system/update"): "admin",
    ("GET", "/api/system/application-update"): "admin",
    ("POST", "/api/system/application-update"): "admin",
    ("GET", "/api/system/device"): "admin",
    ("PATCH", "/api/system/device"): "admin",
    ("POST", "/api/system/device/sync"): "admin",
    ("POST", "/api/system/action"): "admin",
    ("GET", "/api/system/display-control"): "viewer",
    ("PATCH", "/api/system/display-control"): "admin",
    ("POST", "/api/system/display-control/action"): "editor",
    ("GET", "/api/system/player-access"): "admin",
    ("PATCH", "/api/system/player-access"): "admin",
    ("GET", "/api/users"): "admin",
    ("POST", "/api/users"): "admin",
    ("PATCH", "/api/users/{user_id}"): "admin",
    ("DELETE", "/api/users/{user_id}"): "admin",
}


def _uses_login(dependant) -> bool:
    return dependant.call is require_system_login or any(_uses_login(item) for item in dependant.dependencies)


def protected_routes() -> set[tuple[str, str]]:
    found = set()
    for info in pkgutil.iter_modules(route_package.__path__):
        router = getattr(importlib.import_module(f"open_signage.routes.{info.name}"), "router", None)
        if router is None:
            continue
        router_level = any(item.dependency is require_system_login for item in router.dependencies)
        for route in router.routes:
            if isinstance(route, APIRoute) and (router_level or _uses_login(route.dependant)):
                found.update((method, route.path) for method in route.methods)
    return found


def test_every_protected_route_has_a_role():
    routes = protected_routes()
    assert routes - EXPECTED_ROLES.keys() == set(), "Neue Route: Rolle in EXPECTED_ROLES festlegen"
    assert EXPECTED_ROLES.keys() - routes == set(), "Route entfernt: Eintrag aus EXPECTED_ROLES löschen"
    wrong = {key: required_role(*key) for key, role in EXPECTED_ROLES.items() if required_role(*key) != role}
    assert wrong == {}


def login(client: TestClient, username: str = "admin", password: str = "open-signage"):
    return client.post("/api/system/login", json={"username": username, "password": password})


def create_user(client: TestClient, name: str, role: str, password: str = "passwort-123") -> dict:
    response = client.post("/api/users", json={"name": name, "role": role, "password": password})
    assert response.status_code == 201, response.text
    return response.json()


def test_roles_limit_what_users_may_do(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as admin:
        assert login(admin).status_code == 200
        create_user(admin, "redaktion", "editor")
        create_user(admin, "gast", "viewer")
    website = {"name": "Seite", "url": "https://example.org"}
    with TestClient(app) as viewer:
        session = login(viewer, "gast", "passwort-123").json()
        assert session["user"]["role"] == "viewer" and session["can_edit"] is False and session["is_admin"] is False
        assert viewer.get("/api/content").status_code == 200
        denied = viewer.post("/api/content/website", json=website)
        assert denied.status_code == 403
        assert "Redakteur" in denied.json()["detail"]
        assert viewer.get("/api/users").status_code == 403
        # Das eigene Passwort darf jede Rolle ändern.
        assert viewer.post("/api/system/password", json={
            "current_password": "passwort-123", "new_password": "neues-passwort-1"}).status_code == 200
    with TestClient(app) as editor:
        session = login(editor, "redaktion", "passwort-123").json()
        assert session["can_edit"] is True and session["is_admin"] is False
        assert editor.post("/api/content/website", json=website).status_code == 201
        assert editor.get("/api/system/backups").status_code == 403
        assert editor.get("/api/live").json()["publish_token"] == ""
    with TestClient(app) as admin:
        login(admin)
        assert admin.get("/api/live").json()["publish_token"].startswith("obs:")


def test_last_admin_and_self_protection(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        login(client)
        me = client.get("/api/users").json()["users"][0]
        assert client.patch(f"/api/users/{me['id']}", json={"role": "editor"}).status_code == 400
        assert client.patch(f"/api/users/{me['id']}", json={"disabled": True}).status_code == 400
        assert client.delete(f"/api/users/{me['id']}").status_code == 400
        second = create_user(client, "zweiter", "admin")
        # Mit einem zweiten Administrator ist Herabstufen möglich, sich selbst löschen weiterhin nicht.
        assert client.patch(f"/api/users/{me['id']}", json={"role": "editor"}).status_code == 200
        assert client.delete(f"/api/users/{me['id']}").status_code == 403   # jetzt nur noch Redakteur
    with TestClient(app) as other:
        login(other, "zweiter", "passwort-123")
        assert other.patch(f"/api/users/{second['id']}", json={"role": "viewer"}).status_code == 400
        assert other.delete(f"/api/users/{me['id']}").status_code == 204
        duplicate = other.post("/api/users", json={"name": "ZWEITER", "role": "viewer", "password": "passwort-123"})
        assert duplicate.status_code == 409


def test_disabling_or_new_password_ends_sessions(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as admin:
        login(admin)
        editor = create_user(admin, "redaktion", "editor")
        with TestClient(app) as session:
            assert login(session, "redaktion", "passwort-123").status_code == 200
            assert session.get("/api/content").status_code == 200
            assert admin.patch(f"/api/users/{editor['id']}", json={"password": "anderes-passwort"}).status_code == 200
            assert session.get("/api/content").status_code == 401
            assert login(session, "redaktion", "anderes-passwort").status_code == 200
            assert admin.patch(f"/api/users/{editor['id']}", json={"disabled": True}).status_code == 200
            assert session.get("/api/content").status_code == 401
            assert login(session, "redaktion", "anderes-passwort").status_code == 401


def test_lockout_is_per_address_and_username(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        login(client)
        create_user(client, "anna", "editor")
        for _ in range(5):
            assert login(client, "anna", "falsch-falsch").status_code == 401
        assert login(client, "anna", "passwort-123").status_code == 429
        assert login(client).status_code == 200
        # Unbekannte Namen geben dieselbe Meldung wie ein falsches Passwort.
        assert login(client, "niemand", "egal-egal").json()["detail"] == "Benutzername oder Passwort falsch"


def test_login_without_username_means_admin(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        response = client.post("/api/system/login", json={"password": "open-signage"})
        assert response.status_code == 200
        assert response.json()["user"]["name"] == "admin"


def test_player_pairing_needs_editor_or_admin(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        login(client)
        create_user(client, "gast", "viewer")
        create_user(client, "redaktion", "editor")
        assert client.post("/api/player/pair", json={"username": "gast", "password": "passwort-123"}).status_code == 401
        assert client.post("/api/player/pair", json={"username": "redaktion", "password": "passwort-123"}).status_code == 200


def test_legacy_single_password_becomes_admin_user(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    database = tmp_path / "open-signage.sqlite3"
    # Stand vor v0.27: ein Passwort in settings, Sitzungen ohne Benutzer.
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE admin_sessions (token_hash TEXT PRIMARY KEY, expires_at TEXT NOT NULL);
        """)
        connection.execute("INSERT INTO settings VALUES ('admin_password', ?)", (hash_password("altes-passwort"),))
        connection.execute("INSERT INTO settings VALUES ('password_change_required', '0')")
        connection.execute("INSERT INTO admin_sessions VALUES (?, '2999-01-01T00:00:00+00:00')",
                           (hashlib.sha256(b"alte-sitzung").hexdigest(),))
    with TestClient(app) as client:
        client.cookies.set("open_signage_session", "alte-sitzung")
        assert client.get("/api/content").status_code == 401   # alte Sitzung gilt nicht mehr
        assert login(client, "admin", "open-signage").status_code == 401
        session = login(client, "admin", "altes-passwort").json()
        assert session["user"] == {"id": 1, "name": "admin", "role": "admin", "role_label": "Administrator"}
        assert session["password_change_required"] is False
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM settings WHERE key = 'admin_password'").fetchone()[0] == 0


def test_reset_admin_restores_access(tmp_path: Path, monkeypatch):
    from open_signage.reset_admin import reset_admin
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        login(client)
        create_user(client, "zweiter", "admin")
        with TestClient(app) as other:
            login(other, "zweiter", "passwort-123")
            admin_id = other.get("/api/users").json()["users"][0]["id"]
            assert other.patch(f"/api/users/{admin_id}", json={"role": "viewer", "disabled": True}).status_code == 200
    password = reset_admin()
    with TestClient(app) as client:
        session = login(client, "admin", password).json()
        assert session["user"]["role"] == "admin"
        assert session["password_change_required"] is True
        assert login(client, "zweiter", "passwort-123").status_code == 200   # andere Benutzer unverändert
