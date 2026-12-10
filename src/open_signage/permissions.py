"""Welche Rolle braucht welche Anfrage, und was ist im Display-Modus gesperrt?

Nur Administratoren: Gerät, Sicherheit, Benutzer, Sicherungen, Updates, Weiterleitung.
Alles andere: Lesen ab „Betrachter“, Schreiben ab „Redakteur“. Neue Routen ordnet
tests/test_users.py::test_every_protected_route_has_a_role zwingend einer Rolle zu.
"""

from __future__ import annotations

import re

from fastapi import HTTPException

from .accounts import ROLES

ROLE_RANK = {role: rank for rank, role in enumerate(ROLES)}
READ_METHODS = {"GET", "HEAD"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
ALL_METHODS = READ_METHODS | WRITE_METHODS

ADMIN_RULES = tuple((methods, re.compile(pattern)) for methods, pattern in (
    (ALL_METHODS, r"^/api/users(/.*)?$"),
    (ALL_METHODS, r"^/api/system/backups(/.*)?$"),
    (ALL_METHODS, r"^/api/system/update$"),
    (ALL_METHODS, r"^/api/system/application-update$"),
    (ALL_METHODS, r"^/api/system/device(/.*)?$"),
    (ALL_METHODS, r"^/api/system/player-access$"),
    (ALL_METHODS, r"^/api/system/security-status$"),
    (ALL_METHODS, r"^/api/forwarding(/.*)?$"),
    (WRITE_METHODS, r"^/api/system/action$"),
    (WRITE_METHODS, r"^/api/system/settings$"),
    (WRITE_METHODS, r"^/api/system/storage/.+$"),
    (WRITE_METHODS, r"^/api/system/display-control$"),
    (WRITE_METHODS, r"^/api/system/displays/command$"),
    ({"DELETE"}, r"^/api/system/displays/[^/]+$"),
    (WRITE_METHODS, r"^/api/live/(password|setup)$"),
    (WRITE_METHODS, r"^/api/recordings/settings$"),
))
# Eigenes Passwort ändern und abmelden: jede Rolle, auch vor dem Ändern des Initialpassworts.
PASSWORD_CHANGE_PATHS = {"/api/system/password", "/api/system/logout"}
# Was ein Display trotz Verwaltung durch den Controller selbst ändern darf. Benutzer sind gerätebezogen.
DISPLAY_WRITE_RULE = re.compile(
    r"^/api/(system/(password|logout|device|device/sync|action|update|application-update"
    r"|display-control/action|player-access)|users(/.*)?)$"
)


def required_role(method: str, path: str) -> str:
    method = method.upper()
    if path in PASSWORD_CHANGE_PATHS:
        return "viewer"
    if any(method in methods and pattern.match(path) for methods, pattern in ADMIN_RULES):
        return "admin"
    return "viewer" if method in READ_METHODS else "editor"


def has_role(user: dict, role: str) -> bool:
    return ROLE_RANK.get(user.get("role", ""), -1) >= ROLE_RANK[role]


def authorize(user: dict, method: str, path: str, display_mode: bool) -> None:
    """Wirft 403, wenn der angemeldete Benutzer diese Anfrage nicht stellen darf."""
    writing = method.upper() not in READ_METHODS
    if user["must_change_password"] and writing and path not in PASSWORD_CHANGE_PATHS:
        raise HTTPException(status_code=403, detail="Das Initialpasswort muss zuerst auf der Systemseite geändert werden.")
    role = required_role(method, path)
    if not has_role(user, role):
        raise HTTPException(
            status_code=403,
            detail=f"Dafür ist die Rolle {ROLES[role]} nötig (angemeldet als {ROLES[user['role']]}).",
        )
    if display_mode and writing and not DISPLAY_WRITE_RULE.match(path):
        raise HTTPException(status_code=403, detail="Dieses Gerät wird im Display-Modus vollständig vom Controller verwaltet.")
