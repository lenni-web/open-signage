"""Login, logout, password and screen name settings."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth import (DEFAULT_USERNAME, ROLES, change_password, clear_login_failures, create_session,
                    destroy_session, device_mode, ensure_login_allowed, has_role, headless,
                    record_login_failure, require_system_login, screen_name, session_user, set_setting,
                    verify_credentials, verify_user_password)

router = APIRouter()


class LoginRequest(BaseModel):
    # Ohne Namen gilt "admin": so funktionieren Lesezeichen und Skripte aus der Zeit vor den Benutzerkonten weiter.
    username: str = Field(default="", max_length=32)
    password: str = Field(min_length=1, max_length=200)


class ScreenSettings(BaseModel):
    screen_name: str = Field(min_length=1, max_length=100)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


def session_payload(user: dict) -> dict:
    return {"authenticated": True, "screen_name": screen_name(), "device_mode": device_mode(),
            "headless": headless(), "password_change_required": bool(user["must_change_password"]),
            "user": {"id": user["id"], "name": user["name"], "role": user["role"],
                     "role_label": ROLES[user["role"]]},
            "can_edit": has_role(user, "editor"), "is_admin": has_role(user, "admin")}


@router.get("/api/settings")
def get_public_settings():
    return {"screen_name": screen_name()}


@router.get("/api/system/session")
def system_session(request: Request):
    user = session_user(request)
    if not user:
        return {"authenticated": False}
    return session_payload(user)


@router.post("/api/system/login")
def system_login(payload: LoginRequest, request: Request, response: Response):
    username = payload.username.strip() or DEFAULT_USERNAME
    ensure_login_allowed(request, username)
    user = verify_credentials(username, payload.password)
    if not user:
        record_login_failure(request, username)
        raise HTTPException(status_code=401, detail="Benutzername oder Passwort falsch")
    clear_login_failures(request, username)
    create_session(response, user["id"])
    return session_payload(user)


@router.post("/api/system/logout", status_code=204)
def system_logout(request: Request, response: Response):
    destroy_session(request, response)


@router.patch("/api/system/settings")
def update_system_settings(payload: ScreenSettings, _: dict = Depends(require_system_login)):
    name = payload.screen_name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Der Bildschirmname darf nicht leer sein")
    set_setting("screen_name", name)
    return {"screen_name": name}


@router.post("/api/system/password")
def update_system_password(payload: PasswordChange, response: Response,
                           user: dict = Depends(require_system_login)):
    if not verify_user_password(user, payload.current_password):
        raise HTTPException(status_code=400, detail="Das aktuelle Passwort ist falsch")
    change_password(user, payload.new_password, response)
    return {"changed": True}
