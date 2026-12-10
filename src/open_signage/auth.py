from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request, Response

from .database import connect

DEFAULT_PASSWORD = "open-signage"
SESSION_COOKIE = "open_signage_session"
PLAYER_COOKIE = "open_signage_player"
PLAYER_COOKIE_LIFETIME = timedelta(days=400)
SESSION_LIFETIME = timedelta(hours=12)
LOGIN_WINDOW = timedelta(minutes=15)
LOGIN_BLOCK = timedelta(minutes=15)
MAX_LOGIN_FAILURES = 5
LOCAL_PLAYER_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
    "169.254.0.0/16", "fc00::/7", "fe80::/10", "::1/128",
))
LOOPBACK_NETWORKS = tuple(ipaddress.ip_network(network) for network in ("127.0.0.0/8", "::1/128"))
ROLES = {"admin": "Administrator", "editor": "Redakteur", "viewer": "Betrachter"}
ROLE_RANK = {"viewer": 0, "editor": 1, "admin": 2}
USERNAME_PATTERN = r"^[A-Za-z0-9._-]{3,32}$"
DEFAULT_USERNAME = "admin"
READ_METHODS = {"GET", "HEAD"}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
ALL_METHODS = READ_METHODS | WRITE_METHODS
# Nur Administratoren: Gerät, Sicherheit, Benutzer, Sicherungen, Updates, Weiterleitung.
# Alles andere: Lesen ab "Betrachter", Schreiben ab "Redakteur". Neue Routen ordnet
# tests/test_users.py::test_every_protected_route_has_a_role zwingend einer Rolle zu.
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
# Ohne Rücksicht auf ein noch zu änderndes Initialpasswort erlaubt
PASSWORD_CHANGE_PATHS = {"/api/system/password", "/api/system/logout"}
DISPLAY_WRITE_PATHS = {
    "/api/system/password", "/api/system/logout", "/api/system/device",
    "/api/system/device/sync", "/api/system/action", "/api/system/update",
    "/api/system/application-update", "/api/system/display-control/action",
    "/api/system/player-access",
}


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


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
    if migrated not in {"standalone", "controller", "display"}: migrated = "standalone"
    if migrated != value: set_setting("device_role", migrated)
    return migrated


def device_profile() -> str:
    """kiosk: Gerät mit Bildschirm und Player; server: Controller ohne Bildschirm."""
    return "server" if os.environ.get("OPEN_SIGNAGE_PROFILE", "").strip() == "server" else "kiosk"


def headless() -> bool:
    return device_profile() == "server"


def _check_hash(password: str, encoded: str) -> bool:
    try:
        _, salt_hex, digest_hex = encoded.split("$", 2)
        candidate = _password_hash(password, bytes.fromhex(salt_hex)).split("$", 2)[2]
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, digest_hex)


# Wird bei unbekanntem Benutzernamen geprüft, damit die Antwortzeit nichts verrät.
_DUMMY_HASH = "pbkdf2_sha256$" + "00" * 16 + "$" + "00" * 32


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
            encoded = _password_hash(os.environ.get("OPEN_SIGNAGE_INITIAL_PASSWORD", DEFAULT_PASSWORD))
            must_change = os.environ.get("OPEN_SIGNAGE_REQUIRE_INITIAL_PASSWORD_CHANGE", "1") != "0"
        connection.execute(
            "INSERT INTO users(name, role, password_hash, must_change_password, created_at) "
            "VALUES (?, 'admin', ?, ?, ?)",
            (DEFAULT_USERNAME, encoded, int(must_change), datetime.now(UTC).isoformat()),
        )
        connection.execute("DELETE FROM settings WHERE key IN ('admin_password', 'password_change_required')")


def public_user(row) -> dict:
    return {"id": row["id"], "name": row["name"], "role": row["role"], "role_label": ROLES[row["role"]],
            "disabled": bool(row["disabled"]), "must_change_password": bool(row["must_change_password"]),
            "created_at": row["created_at"], "last_login": row["last_login"]}


def get_user(user_id: int) -> dict | None:
    with connect() as connection:
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def verify_credentials(username: str, password: str) -> dict | None:
    """Gibt den aktiven Benutzer zurück, wenn Name und Passwort stimmen."""
    ensure_initial_admin()
    with connect() as connection:
        row = connection.execute("SELECT * FROM users WHERE name = ?", ((username or "").strip(),)).fetchone()
    valid = _check_hash(password, row["password_hash"] if row else _DUMMY_HASH)
    if not row or not valid or row["disabled"]:
        return None
    return dict(row)


def verify_user_password(user: dict, password: str) -> bool:
    current = get_user(user["id"])
    return bool(current) and _check_hash(password, current["password_hash"])


def hash_password(password: str) -> str:
    return _password_hash(password)


def password_change_required(user: dict | None = None) -> bool:
    """Ohne Benutzer: ob irgendein aktiver Administrator noch sein Initialpasswort hat."""
    ensure_initial_admin()
    with connect() as connection:
        if user is not None:
            row = connection.execute("SELECT must_change_password FROM users WHERE id = ?", (user["id"],)).fetchone()
            return bool(row and row["must_change_password"])
        row = connection.execute(
            "SELECT 1 FROM users WHERE role = 'admin' AND disabled = 0 AND must_change_password = 1 LIMIT 1"
        ).fetchone()
    return bool(row)


def required_role(method: str, path: str) -> str:
    method = method.upper()
    if path in PASSWORD_CHANGE_PATHS:
        return "viewer"   # das eigene Passwort ändern und sich abmelden darf jede Rolle
    if any(method in methods and pattern.match(path) for methods, pattern in ADMIN_RULES):
        return "admin"
    return "viewer" if method in READ_METHODS else "editor"


def has_role(user: dict, role: str) -> bool:
    return ROLE_RANK.get(user.get("role", ""), -1) >= ROLE_RANK[role]


def client_key(request: Request, username: str = "") -> str:
    """Fehlversuche zählen je Adresse und Benutzername: ein Angreifer sperrt nicht alle Konten einer Adresse."""
    host = request.client.host if request.client else "unknown"
    return f"{host}|{(username or DEFAULT_USERNAME).strip().lower()}"


def ensure_login_allowed(request: Request, username: str = "") -> None:
    now = datetime.now(UTC)
    with connect() as connection:
        row = connection.execute(
            "SELECT blocked_until FROM login_attempts WHERE client_key = ?", (client_key(request, username),)
        ).fetchone()
    if row and row["blocked_until"] and datetime.fromisoformat(row["blocked_until"]) > now:
        remaining = max(1, int((datetime.fromisoformat(row["blocked_until"]) - now).total_seconds()))
        raise HTTPException(
            status_code=429,
            detail="Zu viele fehlgeschlagene Anmeldungen. Bitte später erneut versuchen.",
            headers={"Retry-After": str(remaining)},
        )


def record_login_failure(request: Request, username: str = "") -> None:
    now = datetime.now(UTC)
    key = client_key(request, username)
    with connect() as connection:
        row = connection.execute(
            "SELECT failed_count, window_started FROM login_attempts WHERE client_key = ?", (key,)
        ).fetchone()
        count = 1
        started = now
        if row:
            try:
                previous_start = datetime.fromisoformat(row["window_started"])
                if now - previous_start <= LOGIN_WINDOW:
                    count = row["failed_count"] + 1
                    started = previous_start
            except ValueError:
                pass
        blocked_until = (now + LOGIN_BLOCK).isoformat() if count >= MAX_LOGIN_FAILURES else None
        connection.execute(
            "INSERT INTO login_attempts(client_key, failed_count, window_started, blocked_until) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(client_key) DO UPDATE SET "
            "failed_count=excluded.failed_count, window_started=excluded.window_started, "
            "blocked_until=excluded.blocked_until",
            (key, count, started.isoformat(), blocked_until),
        )


def clear_login_failures(request: Request, username: str = "") -> None:
    with connect() as connection:
        connection.execute("DELETE FROM login_attempts WHERE client_key = ?", (client_key(request, username),))


def player_token() -> str:
    token = _setting("player_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        set_setting("player_token", token)
    return token


def _client_in(request: Request, networks: tuple) -> bool:
    if not request.client:
        return False
    try:
        address = ipaddress.ip_address(request.client.host.split("%", 1)[0])
    except ValueError:
        return request.client.host == "testclient"
    return any(address in network for network in networks)


def local_player_client(request: Request) -> bool:
    return _client_in(request, LOCAL_PLAYER_NETWORKS)


def lan_player_access_enabled() -> bool:
    return _setting("player_lan_access") != "0"


def automatic_player_client(request: Request) -> bool:
    """Der lokale Kiosk ist immer berechtigt, andere private Netze nur bei aktiver LAN-Freigabe."""
    if _client_in(request, LOOPBACK_NETWORKS):
        return True
    return lan_player_access_enabled() and local_player_client(request)


def set_player_cookie(response: Response) -> None:
    # Bild-, Video- und PDF-Elemente können keinen Authorization-Header senden.
    response.set_cookie(
        PLAYER_COOKIE, player_token(), max_age=int(PLAYER_COOKIE_LIFETIME.total_seconds()),
        httponly=True, samesite="strict",
    )


def require_player(request: Request) -> None:
    authorization = request.headers.get("Authorization", "")
    supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
    if supplied and hmac.compare_digest(supplied, player_token()):
        return
    cookie = request.cookies.get(PLAYER_COOKIE, "")
    if cookie and hmac.compare_digest(cookie, player_token()):
        return
    if session_user(request):
        return
    raise HTTPException(status_code=401, detail="Ungültige Player-Anmeldung")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_user(request: Request) -> dict | None:
    """Benutzer der gültigen Sitzung; gesperrte oder gelöschte Benutzer haben keine."""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        return None
    with connect() as connection:
        row = connection.execute(
            "SELECT users.*, admin_sessions.expires_at AS session_expires FROM admin_sessions "
            "JOIN users ON users.id = admin_sessions.user_id WHERE admin_sessions.token_hash = ?",
            (_token_hash(token),),
        ).fetchone()
    if not row or row["disabled"] or datetime.fromisoformat(row["session_expires"]) <= datetime.now(UTC):
        return None
    user = dict(row)
    user.pop("session_expires", None)
    return user


def require_system_login(request: Request) -> dict:
    """Prüft Anmeldung und Rolle und gibt den angemeldeten Benutzer zurück."""
    with connect() as connection:
        connection.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (datetime.now(UTC).isoformat(),))
    user = session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
    path = request.url.path
    if (
        user["must_change_password"]
        and request.method not in READ_METHODS
        and path not in PASSWORD_CHANGE_PATHS
    ):
        raise HTTPException(
            status_code=403,
            detail="Das Initialpasswort muss zuerst auf der Systemseite geändert werden.",
        )
    role = required_role(request.method, path)
    if not has_role(user, role):
        raise HTTPException(
            status_code=403,
            detail=f"Dafür ist die Rolle {ROLES[role]} nötig (angemeldet als {ROLES[user['role']]}).",
        )
    if (
        device_mode() == "display"
        and request.method not in READ_METHODS
        and path not in DISPLAY_WRITE_PATHS
        and not path.startswith("/api/users")
    ):
        raise HTTPException(
            status_code=403,
            detail="Dieses Gerät wird im Display-Modus vollständig vom Controller verwaltet.",
        )
    return user


def session_is_authenticated(request: Request) -> bool:
    return session_user(request) is not None


def create_session(response: Response, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    with connect() as connection:
        connection.execute(
            "INSERT INTO admin_sessions(token_hash, expires_at, user_id) VALUES (?, ?, ?)",
            (_token_hash(token), (now + SESSION_LIFETIME).isoformat(), user_id),
        )
        connection.execute("UPDATE users SET last_login = ? WHERE id = ?", (now.isoformat(), user_id))
    response.set_cookie(
        SESSION_COOKIE, token, max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True, samesite="strict",
    )


def destroy_session(request: Request, response: Response) -> None:
    token = request.cookies.get(SESSION_COOKIE, "")
    with connect() as connection:
        connection.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (_token_hash(token),))
    response.delete_cookie(SESSION_COOKIE, samesite="strict")


def drop_sessions(user_id: int, except_request: Request | None = None) -> None:
    """Beendet alle Sitzungen eines Benutzers, auf Wunsch außer der laufenden."""
    keep = _token_hash(except_request.cookies.get(SESSION_COOKIE, "")) if except_request else ""
    with connect() as connection:
        connection.execute("DELETE FROM admin_sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep))


def set_user_password(user_id: int, password: str) -> None:
    with connect() as connection:
        connection.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
            (_password_hash(password), user_id),
        )


def change_password(user: dict, password: str, response: Response) -> None:
    """Eigenes Passwort ändern: alle Sitzungen des Benutzers enden, die aktuelle wird erneuert."""
    set_user_password(user["id"], password)
    drop_sessions(user["id"])
    create_session(response, user["id"])
