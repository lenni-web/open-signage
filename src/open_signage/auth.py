"""Anmeldung: Sitzungen, Sperre nach Fehlversuchen und Zugang für Player.

Benutzer und Passwörter stehen in ``accounts``, die Rechte je Anfrage in ``permissions``.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request, Response

from .accounts import DEFAULT_USERNAME, set_user_password, verify_credentials
from .database import connect
from .permissions import authorize, has_role
from .settings import device_mode, get_setting, set_setting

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


# --- Anmeldung mit Sperre nach Fehlversuchen ---------------------------------------------------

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


def authenticate(request: Request, username: str, password: str, minimum_role: str = "viewer") -> dict:
    """Prüft Name und Passwort mit Sperre nach Fehlversuchen und gibt den Benutzer zurück.

    Ohne Namen gilt "admin": so funktionieren Lesezeichen und Skripte aus der Zeit vor den
    Benutzerkonten weiter. Eine zu niedrige Rolle zählt wie ein falsches Passwort.
    """
    username = username.strip() or DEFAULT_USERNAME
    ensure_login_allowed(request, username)
    user = verify_credentials(username, password)
    if not user or not has_role(user, minimum_role):
        record_login_failure(request, username)
        raise HTTPException(status_code=401, detail="Benutzername oder Passwort falsch")
    clear_login_failures(request, username)
    return user


# --- Player ------------------------------------------------------------------------------------

def player_token() -> str:
    token = get_setting("player_token")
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
    return get_setting("player_lan_access") != "0"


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


# --- Sitzungen ---------------------------------------------------------------------------------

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
    """Abhängigkeit für geschützte Routen: prüft Anmeldung und Rolle, gibt den Benutzer zurück."""
    with connect() as connection:
        connection.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (datetime.now(UTC).isoformat(),))
    user = session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
    authorize(user, request.method, request.url.path, display_mode=device_mode() == "display")
    return user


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


def change_password(user: dict, password: str, response: Response) -> None:
    """Eigenes Passwort ändern: alle Sitzungen des Benutzers enden, die aktuelle wird erneuert."""
    set_user_password(user["id"], password)
    drop_sessions(user["id"])
    create_session(response, user["id"])
