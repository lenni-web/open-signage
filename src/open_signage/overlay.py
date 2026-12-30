"""Dauer-Einblendung auf allen Playern: Uhr, Datum und Countdown in einer Bildschirmecke."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from .settings import get_setting, set_setting


class Overlay(BaseModel):
    clock: bool = False
    date: bool = False
    position: Literal["top-left", "top-right", "bottom-left", "bottom-right"] = "top-right"
    countdown_label: str = Field(default="", max_length=80)
    countdown_to: datetime | None = None


def load_overlay() -> dict:
    try:
        overlay = Overlay.model_validate_json(get_setting("overlay") or "{}")
    except ValueError:
        overlay = Overlay()
    return overlay.model_dump(mode="json")


def save_overlay(overlay: Overlay) -> dict:
    if overlay.countdown_to and overlay.countdown_to.tzinfo is None:
        overlay.countdown_to = overlay.countdown_to.astimezone()  # Eingabe ohne Zeitzone = Ortszeit
    set_setting("overlay", overlay.model_dump_json())
    return load_overlay()
