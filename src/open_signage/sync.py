from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

from . import live
from .application_update import request_update as request_application_update
from .database import connect, data_dir, media_dir
from .device_status import local_device_status
from .display_control import display_config, request_display_action, save_display_config
from .overlay import Overlay, load_overlay, save_overlay
from .media_files import file_sha256, referenced_media_files, remember_sha256
from .playlist_sync import apply_epoch_state, epoch_state
from .settings import get_setting, headless, screen_name, set_setting

SYNCED_TABLES = ("playlists", "media_library", "content")
SCREENSHOT_HELPER = Path("/usr/local/sbin/open-signage-screenshot")
SCREENSHOT_WANTED_FOR = timedelta(seconds=90)
SCREENSHOT_MIN_INTERVAL = 10
MAX_SCREENSHOT_BYTES = 1024 * 1024


def pairing_token() -> str:
    token = get_setting("sync_pairing_token")
    if not token:
        token = secrets.token_urlsafe(18); set_setting("sync_pairing_token", token)
    return token


def register_device(device_id: str, name: str, supplied_pairing_token: str) -> str:
    if not secrets.compare_digest(supplied_pairing_token, pairing_token()):
        raise PermissionError("Pairing-Code ist ungültig")
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC).isoformat()
    with connect() as connection:
        connection.execute(
            "INSERT INTO registered_devices(device_id, name, token_hash, registered_at, last_seen) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET name=excluded.name, "
            "token_hash=excluded.token_hash, registered_at=excluded.registered_at, last_seen=excluded.last_seen",
            (device_id, name[:100], hashlib.sha256(token.encode()).hexdigest(), now, now),
        )
    return token


def device_for_token(token: str) -> str | None:
    """Gerätekennung eines registrierten Displays; aktualisiert dessen letzten Kontakt."""
    if not token: return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    with connect() as connection:
        row = connection.execute(
            "SELECT device_id FROM registered_devices WHERE token_hash = ?", (digest,)
        ).fetchone()
        if row:
            connection.execute("UPDATE registered_devices SET last_seen = ? WHERE device_id = ?",
                               (datetime.now(UTC).isoformat(), row["device_id"]))
    return row["device_id"] if row else None


def authenticate_device(token: str) -> bool:
    return device_for_token(token) is not None


def store_device_status(device_id: str, status: dict) -> None:
    with connect() as connection:
        connection.execute(
            "UPDATE registered_devices SET status_json = ?, status_at = ? WHERE device_id = ?",
            (json.dumps(status, ensure_ascii=False), datetime.now(UTC).isoformat(), device_id),
        )


# Befehle, die der Controller an Displays senden darf. Ausgeführt werden sie über
# dieselben festen Systemaktionen wie die Knöpfe am Gerät selbst.
REMOTE_COMMANDS = {
    "application_update": "Anwendungsupdate",
    "reboot": "Neustart",
    "display_on": "Bildschirm einschalten",
    "display_off": "Bildschirm ausschalten",
}


def queue_device_command(device_id: str, action: str) -> bool:
    if action not in REMOTE_COMMANDS:
        raise ValueError(action)
    with connect() as connection:
        changed = connection.execute(
            "UPDATE registered_devices SET pending_command = ?, pending_command_at = ? WHERE device_id = ?",
            (action, datetime.now(UTC).isoformat(), device_id),
        ).rowcount
    return bool(changed)


def take_device_command(device_id: str) -> dict | None:
    """Gibt den ausstehenden Befehl genau einmal aus."""
    with connect() as connection:
        row = connection.execute(
            "SELECT pending_command, pending_command_at FROM registered_devices WHERE device_id = ?", (device_id,)
        ).fetchone()
        if not row or not row["pending_command"]:
            return None
        connection.execute(
            "UPDATE registered_devices SET pending_command = NULL, pending_command_at = NULL WHERE device_id = ?",
            (device_id,),
        )
    return {"action": row["pending_command"], "queued_at": row["pending_command_at"]}


def execute_remote_command(action: str) -> str:
    """Führt einen Controller-Befehl auf diesem Display aus und liefert eine Rückmeldung."""
    try:
        if action == "application_update":
            request_application_update()
            return "Anwendungsupdate angefordert."
        if action == "reboot":
            (data_dir() / "system-action-request").write_text("reboot", encoding="utf-8")
            return "Neustart angefordert."
        if action in {"display_on", "display_off"}:
            request_display_action(action.removeprefix("display_"))
            return "Bildschirm wird eingeschaltet." if action == "display_on" else "Bildschirm wird ausgeschaltet."
    except (OSError, RuntimeError) as error:
        return f"Fehler: {error}"
    return f"Unbekannter Befehl: {action}"


def screenshots_wanted() -> bool:
    """Der Controller wünscht Bildschirmfotos, solange jemand die Display-Übersicht geöffnet hat."""
    until = get_setting("screenshots_wanted_until")
    return bool(until and datetime.fromisoformat(until) > datetime.now(UTC))


def request_screenshots() -> None:
    set_setting("screenshots_wanted_until", (datetime.now(UTC) + SCREENSHOT_WANTED_FOR).isoformat())


def screenshot_path(device_id: str) -> Path:
    return data_dir() / "screenshots" / f"{hashlib.sha256(device_id.encode()).hexdigest()[:24]}.jpg"


def store_device_screenshot(device_id: str, image: bytes) -> None:
    target = screenshot_path(device_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_bytes(image)
    temporary.replace(target)
    with connect() as connection:
        connection.execute("UPDATE registered_devices SET screenshot_at = ? WHERE device_id = ?",
                           (datetime.now(UTC).isoformat(), device_id))


def screenshot_supported() -> bool:
    return not headless() and SCREENSHOT_HELPER.is_file()


def _send_screenshot(controller: str, token: str) -> None:
    """Lädt ein neues Bildschirmfoto hoch und fordert gleich das nächste an."""
    if not screenshot_supported():
        return
    image = data_dir() / "screenshot.jpg"
    request_file = data_dir() / "screenshot-request"
    try:
        mtime = image.stat().st_mtime if image.is_file() else None
        if mtime and str(mtime) != get_setting("screenshot_uploaded_mtime"):
            request = urllib.request.Request(
                urljoin(controller, "api/sync/screenshot"), data=image.read_bytes(), method="POST",
                headers={"Content-Type": "image/jpeg", "Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(request, timeout=15):
                pass
            set_setting("screenshot_uploaded_mtime", str(mtime))
        if not request_file.exists() and (not mtime or time.time() - mtime >= SCREENSHOT_MIN_INTERVAL):
            request_file.write_text("1", encoding="utf-8")
    except (OSError, urllib.error.URLError):
        pass


def poll_controller_command() -> dict | None:
    """Holt einen ausstehenden Befehl vom Controller und führt ihn aus."""
    controller = (get_setting("controller_url") or get_setting("master_url") or "").rstrip("/") + "/"
    token = get_setting("sync_device_token") or ""
    if not controller.startswith(("http://", "https://")) or not token:
        return None
    try:
        response = _request_json(urljoin(controller, "api/sync/commands"), token=token)
    except (OSError, ValueError, urllib.error.URLError):
        return None
    if apply_epoch_state(response.get("playlist_epoch")):
        # Neuer gemeinsamer Startzeitpunkt: sofort melden, damit die Übersicht „bereit“ zeigt.
        report_status_to_controller()
    if response.get("screenshot") is True:
        # Die Display-Übersicht ist geöffnet: Status und Bildschirmfoto im 10-Sekunden-Takt
        # statt nur minütlich, damit „Läuft gerade“ zum Foto passt.
        report_status_to_controller()
        _send_screenshot(controller, token)
    command = response.get("command")
    if not command or not isinstance(command, dict):
        return None
    action = str(command.get("action", ""))
    result = {"action": action, "received_at": datetime.now(UTC).isoformat(),
              "result": execute_remote_command(action)}
    set_setting("remote_command_last", json.dumps(result, ensure_ascii=False))
    return result


def report_status_to_controller() -> bool:
    """Meldet den eigenen Zustand an den Controller für dessen Display-Übersicht."""
    controller = (get_setting("controller_url") or get_setting("master_url") or "").rstrip("/") + "/"
    token = get_setting("sync_device_token") or ""
    if not controller.startswith(("http://", "https://")) or not token:
        return False
    try:
        _request_json(urljoin(controller, "api/sync/status"), "POST", local_device_status(), token)
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return True


def assigned_playlist_id(connection: sqlite3.Connection, device_id: str | None) -> int | None:
    if not device_id:
        return None
    row = connection.execute(
        """SELECT playlists.id FROM registered_devices
           JOIN playlists ON playlists.id = registered_devices.playlist_id
           WHERE registered_devices.device_id = ?""", (device_id,),
    ).fetchone()
    return row["id"] if row else None


def snapshot(device_id: str | None = None) -> dict:
    with connect() as connection:
        playlists = [dict(row) for row in connection.execute("SELECT * FROM playlists ORDER BY id")]
        assigned = assigned_playlist_id(connection, device_id)
        if assigned is not None:
            # Feste Playlist für dieses Display: nur sie ist aktiv, Playlist-Zeitpläne gelten nicht.
            for playlist in playlists:
                playlist["active"] = int(playlist["id"] == assigned)
                playlist["schedule_enabled"] = 0
        media = [dict(row) for row in connection.execute("SELECT * FROM media_library ORDER BY id")]
        content = [dict(row) for row in connection.execute("SELECT * FROM content ORDER BY id")]
        referenced = referenced_media_files(connection)
    files = {}
    for name in sorted(referenced):
        path = media_dir() / name
        if path.is_file():
            files[name] = {"size": path.stat().st_size, "sha256": file_sha256(path)}
    return {"format": 1, "generated_at": datetime.now(UTC).isoformat(),
            "settings": {"screen_name": screen_name()}, "display_control": display_config(),
            "playlist_epoch": epoch_state(), "overlay": load_overlay(),
            "live": {"read_password": live.read_password()},
            "playlists": playlists, "media": media, "content": content, "files": files}


def _request_json(url: str, method: str = "GET", data: dict | None = None, token: str = "") -> dict:
    body = json.dumps(data).encode() if data is not None else None
    headers = {"Content-Type": "application/json"}
    if token: headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        content = response.read()
    return json.loads(content) if content else {}


def sync_from_controller() -> dict:
    controller = (get_setting("controller_url") or get_setting("master_url") or "").rstrip("/") + "/"
    if not controller.startswith(("http://", "https://")): raise RuntimeError("Controller-Adresse fehlt")
    device_id = get_setting("device_id") or ""
    token = get_setting("sync_device_token") or ""
    if not token:
        pair = get_setting("sync_pairing_code") or ""
        response = _request_json(urljoin(controller, "api/sync/register"), "POST", {
            "device_id": device_id, "name": screen_name(), "pairing_token": pair,
        })
        token = response["device_token"]; set_setting("sync_device_token", token)
        set_setting("sync_pairing_code", "")
    data = _request_json(urljoin(controller, "api/sync/snapshot"), token=token)
    for filename, metadata in data.get("files", {}).items():
        if Path(filename).name != filename: continue
        target = media_dir() / filename
        if (target.is_file() and target.stat().st_size == metadata.get("size")
                and file_sha256(target) == metadata.get("sha256")):
            continue
        request = urllib.request.Request(urljoin(controller, f"api/sync/media/{filename}"),
                                         headers={"Authorization": f"Bearer {token}"})
        temporary = target.with_suffix(target.suffix + ".sync")
        with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as output:
            while chunk := response.read(1024 * 1024): output.write(chunk)
        digest = hashlib.sha256()
        with temporary.open("rb") as downloaded:
            while chunk := downloaded.read(1024 * 1024): digest.update(chunk)
        if temporary.stat().st_size != metadata.get("size") or digest.hexdigest() != metadata.get("sha256"):
            temporary.unlink(missing_ok=True)
            raise RuntimeError(f"Mediendatei {filename} wurde unvollständig übertragen")
        temporary.replace(target)
        remember_sha256(target, digest.hexdigest())
    with connect() as connection:
        connection.execute("DELETE FROM content")
        connection.execute("DELETE FROM media_library")
        connection.execute("DELETE FROM playlists")
        skipped = 0
        for table in SYNCED_TABLES:
            # Controller und Display können unterschiedliche Versionen haben:
            # Spalten, die das Display noch nicht kennt, werden ignoriert, und
            # Einträge, die seine Datenbankregeln verletzen (etwa ein neuer
            # Inhaltstyp), werden übersprungen statt den ganzen Abgleich abzubrechen.
            local_columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
            for row in data["media" if table == "media_library" else table]:
                columns = [column for column in row if column in local_columns]
                try:
                    connection.execute(
                        f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                        tuple(row[column] for column in columns),
                    )
                except sqlite3.IntegrityError:
                    skipped += 1
    removed_files = remove_unreferenced_media()
    set_setting("screen_name", data.get("settings", {}).get("screen_name", "Open Signage"))
    save_display_config(data.get("display_control") or display_config())
    apply_epoch_state(data.get("playlist_epoch"))
    if isinstance(data.get("overlay"), dict):  # ältere Controller liefern keine
        try:
            save_overlay(Overlay.model_validate(data["overlay"]))
        except ValueError:
            pass
    read_password = (data.get("live") or {}).get("read_password")
    if read_password: set_setting("live_read_password", read_password)
    live.write_config()
    set_setting("sync_last_success", datetime.now(UTC).isoformat())
    set_setting("sync_last_error", "")
    set_setting("sync_last_warning", (
        f"{skipped} Einträge werden von dieser Version nicht unterstützt – bitte dieses Display aktualisieren."
        if skipped else ""))
    return {"status": "synchronized", "at": get_setting("sync_last_success"),
            "removed_files": removed_files, "skipped": skipped}


def remove_unreferenced_media() -> int:
    """Delete media files that the synchronized state no longer references."""
    with connect() as connection:
        referenced = referenced_media_files(connection)
    removed = 0
    for path in media_dir().iterdir():
        if path.is_file() and path.name not in referenced:
            path.unlink(missing_ok=True); removed += 1
    return removed


def safe_sync_from_controller() -> dict:
    try:
        return sync_from_controller()
    except (OSError, RuntimeError, KeyError, ValueError, sqlite3.Error, urllib.error.URLError) as error:
        set_setting("sync_last_error", str(error)[:500])
        return {"status": "offline", "error": str(error)}


# Backward-compatible aliases for integrations using the pre-0.13 names.
sync_from_master = sync_from_controller
safe_sync_from_master = safe_sync_from_controller
