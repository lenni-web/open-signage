"""Synchrone Playlists und gemeinsamer Neubeginn auf allen Displays."""

from pathlib import Path

from fastapi.testclient import TestClient

from open_signage.settings import get_setting, set_setting
from open_signage.database import initialize
from open_signage.main import app
from open_signage.playlist_sync import START_LEAD_MS, apply_epoch_state, epoch_state, now_ms, restart_together
from open_signage.sync import poll_controller_command, safe_sync_from_controller, snapshot as sync_snapshot

WEBSITE = {"name": "Termine", "url": "https://example.org", "duration_seconds": 8}


def login(client: TestClient) -> None:
    assert client.post("/api/system/login", json={"password": "open-signage"}).status_code == 200


def player_sync(client: TestClient) -> dict:
    token = client.get("/api/player/bootstrap").json()["token"]
    return client.get("/api/player/config", headers={"Authorization": f"Bearer {token}"}).json()["sync"]


def test_sync_needs_fixed_durations_and_reaches_the_player(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        login(client)
        empty = client.patch("/api/playlists/1/sync", json={"synchronized": True})
        assert empty.status_code == 422 and "keine aktiven Inhalte" in empty.json()["detail"]
        assert client.post("/api/content/website", json=WEBSITE).status_code == 201
        enabled = client.patch("/api/playlists/1/sync", json={"synchronized": True})
        assert enabled.status_code == 200
        assert enabled.json()["synchronized"] is True and enabled.json()["sync_problems"] == []
        sync = player_sync(client)
        assert sync["enabled"] is True and abs(sync["server_time"] - now_ms()) < 5000

        # Ein Live-Inhalt hat keine feste Länge: der synchrone Ablauf setzt aus, die Einstellung bleibt.
        assert client.post("/api/content/live", json={"name": "Gottesdienst", "duration_seconds": 60}).status_code == 201
        playlist = client.get("/api/playlists").json()[0]
        assert playlist["synchronized"] is True
        assert any("Live-Übertragung" in problem for problem in playlist["sync_problems"])
        assert player_sync(client)["enabled"] is False
        assert client.patch("/api/playlists/1/sync", json={"synchronized": False}).json()["synchronized"] is False
        assert client.patch("/api/playlists/999/sync", json={"synchronized": True}).status_code == 404


def test_restart_starts_in_the_future_and_keeps_the_running_timeline(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    initialize()
    assert epoch_state() == {"epoch": 0, "previous_epoch": 0}
    before = now_ms()
    first = restart_together()
    assert first["previous_epoch"] == 0
    assert before + START_LEAD_MS <= first["epoch"] <= now_ms() + START_LEAD_MS
    # Zweiter Klick vor dem ersten Start: bis dahin läuft weiter der bisherige Takt (0), nicht der nie begonnene.
    second = restart_together()
    assert second["previous_epoch"] == 0 and second["epoch"] >= first["epoch"]
    # Liegt der Start in der Vergangenheit, wird er zum bisherigen Takt.
    set_setting("playlist_epoch", "1000")
    assert restart_together()["previous_epoch"] == 1000


def test_epoch_state_from_controller_is_validated(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    initialize()
    assert apply_epoch_state({"epoch": 5000, "previous_epoch": 1000}) is True
    assert apply_epoch_state({"epoch": 5000, "previous_epoch": 1000}) is False   # unverändert
    for bad in (None, "x", {"epoch": "5000", "previous_epoch": 0}, {"epoch": True, "previous_epoch": 0},
                {"epoch": -1, "previous_epoch": 0}, {"epoch": 10**15, "previous_epoch": 0}, {"epoch": 1}):
        assert apply_epoch_state(bad) is False
    assert epoch_state() == {"epoch": 5000, "previous_epoch": 1000}


def test_viewers_cannot_restart(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        login(client)
        client.post("/api/users", json={"name": "gast", "role": "viewer", "password": "passwort-123"})
    with TestClient(app) as viewer:
        viewer.post("/api/system/login", json={"username": "gast", "password": "passwort-123"})
        assert viewer.post("/api/playlists/sync/restart").status_code == 403
        assert viewer.patch("/api/playlists/1/sync", json={"synchronized": True}).status_code == 403


def test_controller_hands_start_time_to_displays(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        login(client)
        client.patch("/api/system/device", json={"role": "controller", "controller_url": "", "current_password": "open-signage"})
        pairing = client.get("/api/system/device").json()["pairing_code"]
        token = client.post("/api/sync/register", json={
            "device_id": "display-1", "name": "Foyer", "pairing_token": pairing}).json()["device_token"]
        headers = {"Authorization": f"Bearer {token}"}
        state = client.post("/api/playlists/sync/restart").json()
        # Die 10-Sekunden-Abfrage und der Snapshot tragen den Startzeitpunkt.
        assert client.get("/api/sync/commands", headers=headers).json()["playlist_epoch"] == state
        assert client.get("/api/sync/snapshot", headers=headers).json()["playlist_epoch"] == state
        overview = client.get("/api/system/displays").json()["sync_start"]
        assert overview["epoch"] == state["epoch"] and overview["confirmed"] == 0 and overview["total"] == 1
        client.post("/api/sync/status", headers=headers, json={"playlist_epoch": state["epoch"]})
        assert client.get("/api/system/displays").json()["sync_start"]["confirmed"] == 1


def test_display_takes_start_time_from_command_poll_and_snapshot(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    initialize()
    set_setting("device_role", "display")
    set_setting("controller_url", "http://controller.local:8080")
    set_setting("sync_device_token", "token")
    reported = []
    monkeypatch.setattr("open_signage.sync.report_status_to_controller", lambda: reported.append(True) or True)
    monkeypatch.setattr("open_signage.sync._request_json", lambda *args, **kwargs: {
        "command": None, "screenshot": False, "playlist_epoch": {"epoch": 7000, "previous_epoch": 3000}})
    poll_controller_command()
    assert epoch_state() == {"epoch": 7000, "previous_epoch": 3000}
    assert reported == [True]   # neuer Startzeitpunkt wird sofort gemeldet
    poll_controller_command()
    assert reported == [True]   # unverändert: keine zusätzliche Meldung

    controller_data = sync_snapshot()
    controller_data["playlist_epoch"] = {"epoch": 9000, "previous_epoch": 7000}
    monkeypatch.setattr("open_signage.sync._request_json", lambda *args, **kwargs: controller_data)
    assert safe_sync_from_controller()["status"] == "synchronized"
    assert get_setting("playlist_epoch") == "9000"
