"""Synchrone Playlists: alle Player zeigen zur selben Zeit dieselbe Folie.

Die aktuelle Folie ergibt sich aus der Uhrzeit und einem gemeinsamen Startzeitpunkt
(``playlist_epoch``, Millisekunden seit 1970). Jeder Player rechnet selbst; nötig ist
nur eine synchronisierte Uhr (NTP) auf allen Geräten. „Gemeinsam neu beginnen“ setzt
einen Startzeitpunkt in der Zukunft. Bis dahin gilt der bisherige (``previous``), damit
die Wiedergabe nicht springt; zum neuen Zeitpunkt beginnen alle mit der ersten Folie.
"""

from __future__ import annotations

import time

from .database import connect
from .settings import get_setting, set_setting

EPOCH_KEY = "playlist_epoch"
PREVIOUS_KEY = "playlist_epoch_previous"
# Displays holen den Startzeitpunkt spätestens nach 10 s (Befehlsabfrage); 30 s lassen Reserve.
START_LEAD_MS = 30_000
MAX_EPOCH_MS = 10**14


def now_ms() -> int:
    return int(time.time() * 1000)


def _read(key: str) -> int:
    try:
        value = int(get_setting(key) or 0)
    except ValueError:
        return 0
    return value if 0 <= value < MAX_EPOCH_MS else 0


def epoch_state() -> dict:
    return {"epoch": _read(EPOCH_KEY), "previous_epoch": _read(PREVIOUS_KEY)}


def apply_epoch_state(state) -> bool:
    """Übernimmt den Startzeitpunkt des Controllers; liefert True bei einer Änderung."""
    if not isinstance(state, dict):
        return False
    values = {}
    for key, setting in (("epoch", EPOCH_KEY), ("previous_epoch", PREVIOUS_KEY)):
        value = state.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < MAX_EPOCH_MS:
            return False
        values[setting] = value
    if all(_read(setting) == value for setting, value in values.items()):
        return False
    for setting, value in values.items():
        set_setting(setting, str(value))
    return True


def restart_together(lead_ms: int = START_LEAD_MS) -> dict:
    """Alle synchronen Playlists beginnen in ``lead_ms`` gemeinsam bei der ersten Folie."""
    current = now_ms()
    state = epoch_state()
    running = state["epoch"] if state["epoch"] <= current else state["previous_epoch"]
    set_setting(PREVIOUS_KEY, str(running))
    set_setting(EPOCH_KEY, str(current + lead_ms))
    return epoch_state()


def sync_problems(playlist_id: int) -> list[str]:
    """Gründe, warum eine Playlist nicht synchron laufen kann (leer = möglich)."""
    with connect() as connection:
        rows = connection.execute(
            "SELECT name, kind, play_to_end FROM content WHERE playlist_id = ? AND enabled = 1 ORDER BY position, id",
            (playlist_id,),
        ).fetchall()
    if not rows:
        return ["Die Playlist hat keine aktiven Inhalte."]
    problems = []
    for row in rows:
        if row["kind"] == "live":
            problems.append(f"„{row['name']}“ ist eine Live-Übertragung ohne feste Länge.")
        elif row["kind"] == "video" and row["play_to_end"]:
            problems.append(f"Video „{row['name']}“ läuft „bis Ende“: bitte eine feste Anzeigedauer eintragen.")
    return problems


def player_sync_state(active_playlist_id: int) -> dict:
    """Für den Player: ob die angezeigte Playlist synchron läuft, mit Startzeitpunkten und Serverzeit."""
    with connect() as connection:
        row = connection.execute("SELECT synchronized FROM playlists WHERE id = ?", (active_playlist_id,)).fetchone()
    enabled = bool(row and row["synchronized"]) and not sync_problems(active_playlist_id)
    return {"enabled": enabled, **epoch_state(), "server_time": now_ms()}
