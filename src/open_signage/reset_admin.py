"""Notfallzugang: setzt den Administrator "admin" zurück, wenn kein Passwort mehr bekannt ist.

Aufruf auf dem Gerät (als root, im Namen des Dienstbenutzers):

    sudo -u open-signage OPEN_SIGNAGE_DATA_DIR=/var/lib/open-signage \\
        /opt/open-signage/.venv/bin/python -m open_signage.reset_admin

Legt "admin" an, falls er fehlt, macht ihn zum aktiven Administrator, vergibt ein
zufälliges Passwort, das bei der nächsten Anmeldung geändert werden muss, und
beendet seine Sitzungen. Andere Benutzer bleiben unverändert.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

from .auth import DEFAULT_USERNAME, ensure_initial_admin, hash_password
from .database import connect, initialize


def reset_admin() -> str:
    initialize()
    ensure_initial_admin()
    password = secrets.token_urlsafe(12)
    with connect() as connection:
        row = connection.execute("SELECT id FROM users WHERE name = ?", (DEFAULT_USERNAME,)).fetchone()
        if row:
            connection.execute(
                "UPDATE users SET role = 'admin', disabled = 0, must_change_password = 1, password_hash = ? "
                "WHERE id = ?", (hash_password(password), row["id"]))
            connection.execute("DELETE FROM admin_sessions WHERE user_id = ?", (row["id"],))
        else:
            connection.execute(
                "INSERT INTO users(name, role, password_hash, must_change_password, created_at) "
                "VALUES (?, 'admin', ?, 1, ?)", (DEFAULT_USERNAME, hash_password(password), datetime.now(UTC).isoformat()))
    return password


if __name__ == "__main__":
    print(f'Administrator "{DEFAULT_USERNAME}" zurückgesetzt. Neues Passwort: {reset_admin()}')
    print("Bitte nach der Anmeldung sofort ändern.")
