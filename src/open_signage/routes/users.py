"""Benutzerkonten mit Rollen (nur Administratoren, siehe auth.ADMIN_RULES)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import (ROLES, USERNAME_PATTERN, drop_sessions, hash_password, public_user, require_system_login,
                    set_user_password)
from ..database import connect

router = APIRouter()

ROLE_PATTERN = r"^(admin|editor|viewer)$"


class UserCreate(BaseModel):
    name: str = Field(pattern=USERNAME_PATTERN)
    role: str = Field(pattern=ROLE_PATTERN)
    password: str = Field(min_length=8, max_length=200)


class UserUpdate(BaseModel):
    role: str | None = Field(default=None, pattern=ROLE_PATTERN)
    disabled: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=200)


def _load(connection: sqlite3.Connection, user_id: int):
    row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    return row


def _is_last_active_admin(connection: sqlite3.Connection, row) -> bool:
    if row["role"] != "admin" or row["disabled"]:
        return False
    count = connection.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0").fetchone()[0]
    return count <= 1


@router.get("/api/users")
def list_users(_: dict = Depends(require_system_login)):
    with connect() as connection:
        rows = connection.execute("SELECT * FROM users ORDER BY name COLLATE NOCASE").fetchall()
    return {"users": [public_user(row) for row in rows], "roles": ROLES}


@router.post("/api/users", status_code=201)
def create_user(payload: UserCreate, _: dict = Depends(require_system_login)):
    try:
        with connect() as connection:
            cursor = connection.execute(
                "INSERT INTO users(name, role, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (payload.name, payload.role, hash_password(payload.password), datetime.now(UTC).isoformat()),
            )
            row = _load(connection, cursor.lastrowid)
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="Dieser Benutzername ist schon vergeben") from error
    return public_user(row)


@router.patch("/api/users/{user_id}")
def update_user(user_id: int, payload: UserUpdate, request: Request, me: dict = Depends(require_system_login)):
    with connect() as connection:
        row = _load(connection, user_id)
        last_admin = _is_last_active_admin(connection, row)
        if payload.role is not None and payload.role != "admin" and last_admin:
            raise HTTPException(status_code=400, detail="Der letzte Administrator kann nicht herabgestuft werden")
        if payload.disabled:
            if row["id"] == me["id"]:
                raise HTTPException(status_code=400, detail="Du kannst dich nicht selbst sperren")
            if last_admin:
                raise HTTPException(status_code=400, detail="Der letzte Administrator kann nicht gesperrt werden")
        if payload.role is not None:
            connection.execute("UPDATE users SET role = ? WHERE id = ?", (payload.role, user_id))
        if payload.disabled is not None:
            connection.execute("UPDATE users SET disabled = ? WHERE id = ?", (int(payload.disabled), user_id))
    if payload.password is not None:
        set_user_password(user_id, payload.password)
    if payload.disabled or payload.password is not None:
        # Gesperrt oder neues Passwort: andere Sitzungen enden, die eigene laufende bleibt.
        drop_sessions(user_id, request if user_id == me["id"] else None)
    with connect() as connection:
        return public_user(_load(connection, user_id))


@router.delete("/api/users/{user_id}", status_code=204)
def delete_user(user_id: int, me: dict = Depends(require_system_login)):
    with connect() as connection:
        row = _load(connection, user_id)
        if row["id"] == me["id"]:
            raise HTTPException(status_code=400, detail="Du kannst dich nicht selbst löschen")
        if _is_last_active_admin(connection, row):
            raise HTTPException(status_code=400, detail="Der letzte Administrator kann nicht gelöscht werden")
        connection.execute("DELETE FROM admin_sessions WHERE user_id = ?", (user_id,))
        connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
