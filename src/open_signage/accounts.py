"""Benutzerkonten: Rollen, Passwörter und der Administrator „admin“."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import UTC, datetime

from .database import connect

# Einzige Liste der Rollen, aufsteigend nach Rechten. Die Datenbank prüft dieselben Namen (CHECK).
ROLES = {"viewer": "Betrachter", "editor": "Redakteur", "admin": "Administrator"}
ROLE_PATTERN = f"^({'|'.join(ROLES)})$"
USERNAME_PATTERN = r"^[A-Za-z0-9._-]{3,32}$"
DEFAULT_USERNAME = "admin"
DEFAULT_PASSWORD = "open-signage"
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 200


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def check_password(password: str, encoded: str) -> bool:
    try:
        _, salt_hex, digest_hex = encoded.split("$", 2)
        candidate = hash_password(password, bytes.fromhex(salt_hex)).split("$", 2)[2]
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, digest_hex)


# Wird bei unbekanntem Benutzernamen geprüft, damit die Antwortzeit nichts verrät.
_DUMMY_HASH = "pbkdf2_sha256$" + "00" * 16 + "$" + "00" * 32


def insert_user(connection: sqlite3.Connection, name: str, role: str, password_hash: str,
                must_change_password: bool = False) -> int:
    """Legt einen Benutzer an; ein vergebener Name löst ``sqlite3.IntegrityError`` aus."""
    cursor = connection.execute(
        "INSERT INTO users(name, role, password_hash, must_change_password, created_at) VALUES (?, ?, ?, ?, ?)",
        (name, role, password_hash, int(must_change_password), datetime.now(UTC).isoformat()),
    )
    return cursor.lastrowid


def ensure_initial_admin() -> None:
    """Legt beim ersten Start den Administrator "admin" an.

    Ältere Installationen hatten ein einziges Verwaltungspasswort (Setting
    ``admin_password``); es wird unverändert zum Passwort dieses Benutzers.
    """
    with connect() as connection:
        if connection.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return
        legacy = connection.execute("SELECT value FROM settings WHERE key = 'admin_password'").fetchone()
        legacy_change = connection.execute(
            "SELECT value FROM settings WHERE key = 'password_change_required'").fetchone()
        if legacy:
            encoded = legacy["value"]
            must_change = bool(legacy_change and legacy_change["value"] == "1")
        else:
            encoded = hash_password(os.environ.get("OPEN_SIGNAGE_INITIAL_PASSWORD", DEFAULT_PASSWORD))
            must_change = os.environ.get("OPEN_SIGNAGE_REQUIRE_INITIAL_PASSWORD_CHANGE", "1") != "0"
        insert_user(connection, DEFAULT_USERNAME, "admin", encoded, must_change)
        connection.execute("DELETE FROM settings WHERE key IN ('admin_password', 'password_change_required')")


def public_user(row) -> dict:
    """Benutzer ohne Passwort-Hash, wie ihn die Oberfläche sieht."""
    return {"id": row["id"], "name": row["name"], "role": row["role"], "role_label": ROLES[row["role"]],
            "disabled": bool(row["disabled"]), "must_change_password": bool(row["must_change_password"]),
            "created_at": row["created_at"], "last_login": row["last_login"]}


def get_user(user_id: int) -> dict | None:
    with connect() as connection:
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def verify_credentials(username: str, password: str) -> dict | None:
    """Gibt den aktiven Benutzer zurück, wenn Name und Passwort stimmen."""
    with connect() as connection:
        row = connection.execute("SELECT * FROM users WHERE name = ?", ((username or "").strip(),)).fetchone()
    valid = check_password(password, row["password_hash"] if row else _DUMMY_HASH)
    if not row or not valid or row["disabled"]:
        return None
    return dict(row)


def verify_user_password(user: dict, password: str) -> bool:
    current = get_user(user["id"])
    return bool(current) and check_password(password, current["password_hash"])


def set_user_password(user_id: int, password: str) -> None:
    with connect() as connection:
        connection.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
            (hash_password(password), user_id),
        )


def admin_password_change_pending() -> bool:
    """Ob ein aktiver Administrator noch sein Initialpasswort hat (für den Sicherheitsstatus)."""
    with connect() as connection:
        row = connection.execute(
            "SELECT 1 FROM users WHERE role = 'admin' AND disabled = 0 AND must_change_password = 1 LIMIT 1"
        ).fetchone()
    return bool(row)
