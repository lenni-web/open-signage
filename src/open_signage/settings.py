"""Gespeicherte Einstellungen (Tabelle ``settings``) und daraus abgeleitete Gerätewerte."""

from __future__ import annotations

import os

from .database import connect

DEVICE_MODES = {"standalone", "controller", "display"}


def _setting(key: str) -> str | None:
    with connect() as connection:
        row = connection.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(key: str, value: str) -> None:
    with connect() as connection:
        connection.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def get_setting(key: str, default: str | None = None) -> str | None:
    return _setting(key) or default


def screen_name() -> str:
    return _setting("screen_name") or "Open Signage"


def device_mode() -> str:
    value = _setting("device_role") or "standalone"
    migrated = {"master": "controller", "slave": "display"}.get(value, value)
    if migrated not in DEVICE_MODES: migrated = "standalone"
    if migrated != value: set_setting("device_role", migrated)
    return migrated


def device_profile() -> str:
    """kiosk: Gerät mit Bildschirm und Player; server: Controller ohne Bildschirm."""
    return "server" if os.environ.get("OPEN_SIGNAGE_PROFILE", "").strip() == "server" else "kiosk"


def headless() -> bool:
    return device_profile() == "server"
