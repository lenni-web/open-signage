"""Device information, updates, device role and display control."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import live
from ..accounts import admin_password_change_pending, verify_user_password
from ..application_update import (request_update as request_application_update, update_status as
                                  application_update_status)
from ..auth import lan_player_access_enabled, require_system_login
from ..backup import list_backups
from ..database import connect, data_dir
from ..device_status import local_device_status, player_status
from ..display_control import (display_config, display_status, request_display_action,
                               save_display_config, schedule_analysis)
from ..playlist_sync import epoch_state, now_ms
from ..settings import device_mode, get_setting, headless, set_setting
from ..sync import (pairing_token, queue_device_command, request_screenshots, safe_sync_from_controller,
                    screenshot_path)
from ..system_info import collect_system_info, local_ipv4_addresses
from ..system_update import request_update, update_status
from ..version import __version__

router = APIRouter()

# Displays melden sich minütlich; nach drei verpassten Meldungen gelten sie als offline.
DISPLAY_ONLINE_SECONDS = 180


class DeviceSettings(BaseModel):
    role: str = Field(pattern=r"^(standalone|controller|display)$")
    controller_url: str = Field(default="", max_length=2048)
    pairing_code: str = Field(default="", max_length=200)
    current_password: str = Field(default="", max_length=200)


class SystemAction(BaseModel):
    action: str = Field(pattern=r"^(restart_service|reboot|poweroff)$")


class DisplayScheduleEntry(BaseModel):
    weekday: int = Field(ge=0, le=6)
    on: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    off: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class DisplayControlSettings(BaseModel):
    cec_address: str = Field(default="0", pattern=r"^[0-9A-Fa-f]$")
    activate_source: bool = True
    fallback_hdmi_signal: bool = True
    resolution_mode: str = Field(default="1080p60", pattern=r"^(auto|1080p60|1080p50|720p60)$")
    transition_ms: int = Field(default=4000, ge=1000, le=6000)
    schedule_enabled: bool = False
    schedule_entries: list[DisplayScheduleEntry] = Field(default_factory=list, max_length=100)


class DisplayAction(BaseModel):
    action: str = Field(pattern=r"^(on|off|status|resolution)$")


class PlayerAccessSettings(BaseModel):
    lan_access: bool


@router.get("/api/system/monitoring")
def monitoring(_: None = Depends(require_system_login)):
    info = collect_system_info()
    with connect() as connection:
        events = connection.execute(
            "SELECT * FROM player_events ORDER BY id DESC LIMIT 20"
        ).fetchall()
    player = player_status()
    disk = info["disk"]
    free_ratio = (disk["total_bytes"] - disk["used_bytes"]) / disk["total_bytes"] if disk["total_bytes"] else 0
    warnings = []
    if free_ratio < 0.1:
        warnings.append("Weniger als 10 % Datenspeicher frei.")
    if info["temperature_celsius"] is not None and info["temperature_celsius"] >= 80:
        warnings.append("CPU-Temperatur beträgt mindestens 80 °C.")
    warnings += info["clock"]["warnings"]
    return {
        "player": player,
        "disk": disk,
        "temperature_celsius": info["temperature_celsius"],
        "clock": info["clock"],
        "warnings": warnings,
        "events": [dict(event) for event in events],
        "system_update": update_status(),
        "application_update": application_update_status(),
        "version": __version__,
    }


@router.get("/api/system/displays")
def display_overview(_: None = Depends(require_system_login)):
    if device_mode() != "controller":
        return {"enabled": False, "controller": None, "displays": []}
    now = datetime.now(UTC)
    # Solange jemand die Übersicht offen hat, schicken die Displays Bildschirmfotos.
    request_screenshots()
    with connect() as connection:
        rows = connection.execute(
            "SELECT device_id, name, last_seen, status_json, status_at, pending_command, pending_command_at, "
            "playlist_id, screenshot_at FROM registered_devices ORDER BY name"
        ).fetchall()
        playlists = [dict(row) for row in connection.execute("SELECT id, name FROM playlists ORDER BY name COLLATE NOCASE")]
    displays = []
    for row in rows:
        try:
            status = json.loads(row["status_json"]) if row["status_json"] else None
        except ValueError:
            status = None
        age = (now - datetime.fromisoformat(row["status_at"])).total_seconds() if row["status_at"] else None
        displays.append({
            "device_id": row["device_id"], "name": row["name"], "last_seen": row["last_seen"],
            "status": status, "status_at": row["status_at"],
            "online": age is not None and age < DISPLAY_ONLINE_SECONDS,
            "pending_command": row["pending_command"], "pending_command_at": row["pending_command_at"],
            "playlist_id": row["playlist_id"] if any(item["id"] == row["playlist_id"] for item in playlists) else None,
            "screenshot_at": row["screenshot_at"],
        })
    state = epoch_state()
    confirmed = sum(1 for item in displays if (item["status"] or {}).get("playlist_epoch") == state["epoch"])
    return {"enabled": True, "controller": local_device_status(), "controller_addresses": local_ipv4_addresses(),
            "live": live.player_state(), "playlists": playlists, "displays": displays,
            "sync_start": {**state, "server_time": now_ms(), "confirmed": confirmed, "total": len(displays)}}


@router.get("/api/system/displays/{device_id}/screenshot")
def display_screenshot(device_id: str, _: None = Depends(require_system_login)):
    path = screenshot_path(device_id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Noch kein Bildschirmfoto")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.delete("/api/system/displays/{device_id}", status_code=204)
def remove_display(device_id: str, _: None = Depends(require_system_login)):
    """Entfernt ein gekoppeltes Display; sein Geräte-Token wird damit ungültig."""
    if device_mode() != "controller":
        raise HTTPException(status_code=409, detail="Nur ein Controller verwaltet Displays")
    with connect() as connection:
        removed = connection.execute("DELETE FROM registered_devices WHERE device_id = ?", (device_id,)).rowcount
    if not removed:
        raise HTTPException(status_code=404, detail="Unbekanntes Display")
    screenshot_path(device_id).unlink(missing_ok=True)


class DisplayPlaylist(BaseModel):
    playlist_id: int | None = None


@router.put("/api/system/displays/{device_id}/playlist")
def assign_display_playlist(device_id: str, payload: DisplayPlaylist, _: None = Depends(require_system_login)):
    """Weist einem Display eine feste Playlist zu; ohne Angabe folgt es wieder dem Controller."""
    if device_mode() != "controller":
        raise HTTPException(status_code=409, detail="Nur ein Controller kann Displays Playlists zuweisen")
    with connect() as connection:
        if payload.playlist_id is not None and not connection.execute(
                "SELECT 1 FROM playlists WHERE id = ?", (payload.playlist_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Playlist nicht gefunden")
        changed = connection.execute("UPDATE registered_devices SET playlist_id = ? WHERE device_id = ?",
                                     (payload.playlist_id, device_id)).rowcount
    if not changed:
        raise HTTPException(status_code=404, detail="Unbekanntes Display")
    return {"device_id": device_id, "playlist_id": payload.playlist_id}


class DisplayCommand(BaseModel):
    action: str = Field(pattern=r"^(application_update|reboot|display_on|display_off)$")
    device_ids: list[str] | None = Field(default=None, max_length=200)


@router.post("/api/system/displays/command", status_code=202)
def command_displays(payload: DisplayCommand, _: None = Depends(require_system_login)):
    """Sendet einen Befehl an einzelne oder (ohne Auswahl) alle gekoppelten Displays."""
    if device_mode() != "controller":
        raise HTTPException(status_code=409, detail="Nur ein Controller kann Displays steuern")
    with connect() as connection:
        known = [row["device_id"] for row in connection.execute("SELECT device_id FROM registered_devices")]
    targets = known if payload.device_ids is None else [item for item in payload.device_ids if item in known]
    if payload.device_ids is not None and len(targets) != len(set(payload.device_ids)):
        raise HTTPException(status_code=404, detail="Unbekanntes Display")
    for device_id in targets:
        queue_device_command(device_id, payload.action)
    return {"queued": len(targets), "action": payload.action}


@router.get("/api/system/info")
def system_info(_: None = Depends(require_system_login)):
    return collect_system_info()


@router.get("/api/system/security-status")
def security_status(request: Request, _: None = Depends(require_system_login)):
    with connect() as connection:
        integrity_at = connection.execute(
            "SELECT value FROM maintenance_state WHERE key = 'last_integrity_check'"
        ).fetchone()
        integrity_result = connection.execute(
            "SELECT value FROM maintenance_state WHERE key = 'last_integrity_result'"
        ).fetchone()
    backups = list_backups()
    info = collect_system_info()
    checks = {
        "initial_password_changed": not admin_password_change_pending(),
        "player_token_available": bool(get_setting("player_token")),
        "database_integrity_ok": bool(integrity_result and json.loads(integrity_result["value"]) == ["ok"]),
        "backup_available": bool(backups),
        "storage_healthy": info["disk"]["used_bytes"] < info["disk"]["total_bytes"] * 0.9,
        "https": request.url.scheme == "https",
        "clock_synchronized": info["clock"]["synchronized"] is not False,
    }
    return {"checks": checks, "integrity_checked_at": integrity_at["value"] if integrity_at else None,
            "last_backup_at": backups[0]["created_at"] if backups else None,
            "warnings": [name for name, ok in checks.items() if not ok]}


@router.get("/api/system/update")
def get_system_update(_: None = Depends(require_system_login)):
    return update_status()


@router.post("/api/system/update", status_code=202)
def start_system_update(_: None = Depends(require_system_login)):
    try:
        return request_update()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get("/api/system/application-update")
def get_application_update(_: None = Depends(require_system_login)):
    return application_update_status()


@router.post("/api/system/application-update", status_code=202)
def start_application_update(_: None = Depends(require_system_login)):
    try:
        return request_application_update()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get("/api/system/device")
def get_device_settings(_: None = Depends(require_system_login)):
    device_id = get_setting("device_id")
    if not device_id:
        device_id = str(uuid.uuid4())
        set_setting("device_id", device_id)
    role = device_mode()
    controller_url = get_setting("controller_url") or get_setting("master_url", "") or ""
    if controller_url and not get_setting("controller_url"): set_setting("controller_url", controller_url)
    with connect() as connection:
        devices = [dict(row) for row in connection.execute(
            "SELECT device_id, name, registered_at, last_seen FROM registered_devices ORDER BY name"
        )] if role == "controller" else []
    last_success = get_setting("sync_last_success", "")
    last_error = get_setting("sync_last_error", "")
    last_warning = get_setting("sync_last_warning", "") if role == "display" else ""
    status = "bereit" if role != "display" else (
        f"zuletzt {last_success}" if last_success else f"offline: {last_error}" if last_error else "noch nicht verbunden")
    if last_warning: status += f" · {last_warning}"
    return {"device_id": device_id, "role": role, "controller_url": controller_url,
            "pairing_code": pairing_token() if role == "controller" else "",
            "registered_devices": devices, "last_success": last_success, "last_error": last_error,
            "last_warning": last_warning, "sync_status": status}


@router.patch("/api/system/device")
def update_device_settings(payload: DeviceSettings, user: dict = Depends(require_system_login)):
    if payload.role != device_mode() and not verify_user_password(user, payload.current_password):
        raise HTTPException(status_code=400, detail="Für den Moduswechsel ist das aktuelle Administratorpasswort erforderlich")
    if payload.role == "display" and headless():
        raise HTTPException(status_code=422, detail="Ein Server ohne Bildschirm kann kein Display sein")
    if payload.role == "display" and not payload.controller_url.strip():
        raise HTTPException(status_code=422, detail="Für ein Display ist die Controller-Adresse erforderlich")
    set_setting("device_role", payload.role)
    set_setting("controller_url", payload.controller_url.strip())
    if payload.pairing_code.strip():
        set_setting("sync_pairing_code", payload.pairing_code.strip())
        set_setting("sync_device_token", "")
    live.write_config()
    return get_device_settings(user)


@router.post("/api/system/device/sync")
def sync_device_now(_: None = Depends(require_system_login)):
    if device_mode() != "display":
        raise HTTPException(status_code=409, detail="Nur ein Display kann vom Controller synchronisieren")
    result = safe_sync_from_controller()
    if result["status"] == "offline": raise HTTPException(status_code=502, detail=result["error"])
    return result


@router.post("/api/system/action", status_code=202)
def request_system_action(payload: SystemAction, _: None = Depends(require_system_login)):
    (data_dir() / "system-action-request").write_text(payload.action, encoding="utf-8")
    return {"queued": True, "action": payload.action}


@router.get("/api/system/display-control")
def get_display_control(_: None = Depends(require_system_login)):
    config = display_config()
    return {"config": config, "status": display_status(), "schedule": schedule_analysis(config)}


@router.patch("/api/system/display-control")
def update_display_control(payload: DisplayControlSettings, _: None = Depends(require_system_login)):
    if any(entry.on == entry.off for entry in payload.schedule_entries):
        raise HTTPException(status_code=422, detail="Ein- und Ausschaltzeit müssen unterschiedlich sein")
    config = payload.model_dump()
    config["cec_address"] = config["cec_address"].upper()
    config["schedule_entries"] = sorted(
        config["schedule_entries"], key=lambda entry: (entry["weekday"], entry["on"], entry["off"])
    )
    save_display_config(config)
    request_display_action("resolution")
    return {"config": config, "status": display_status(), "schedule": schedule_analysis(config)}


@router.post("/api/system/display-control/action", status_code=202)
def start_display_action(payload: DisplayAction, _: None = Depends(require_system_login)):
    if headless():
        raise HTTPException(status_code=409, detail="Dieser Server hat keinen eigenen Bildschirm")
    request_display_action(payload.action)
    return {"queued": True, "action": payload.action}


@router.get("/api/system/player-access")
def get_player_access(_: None = Depends(require_system_login)):
    return {"lan_access": lan_player_access_enabled()}


@router.patch("/api/system/player-access")
def update_player_access(payload: PlayerAccessSettings, _: None = Depends(require_system_login)):
    set_setting("player_lan_access", "1" if payload.lan_access else "0")
    return {"lan_access": lan_player_access_enabled()}
