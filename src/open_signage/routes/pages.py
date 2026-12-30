"""HTML pages, health check and media file delivery."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from ..auth import automatic_player_client, require_player
from ..database import media_dir
from ..pdf_pages import pages_dir
from ..version import __version__
from .common import STATIC_DIR

router = APIRouter()


@router.get("/", include_in_schema=False)
def admin_page():
    html = (STATIC_DIR / "admin.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("@@VERSION@@", __version__), headers={"Cache-Control": "no-store"})


@router.get("/player", include_in_schema=False)
def player_page():
    html = (STATIC_DIR / "player.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("@@VERSION@@", __version__), headers={"Cache-Control": "no-store"})


@router.get("/api/health")
def health():
    return {"status": "ok", "version": __version__}


@router.get("/media/{filename}", include_in_schema=False)
def serve_media(filename: str, request: Request):
    if not automatic_player_client(request):
        require_player(request)
    safe_name = Path(filename).name
    if safe_name != filename:
        raise HTTPException(status_code=404)
    path = media_dir() / safe_name
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(
        path,
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/pdf-pages/{filename}/{page}", include_in_schema=False)
def serve_pdf_page(filename: str, page: str, request: Request):
    if not automatic_player_client(request):
        require_player(request)
    path = (pages_dir() / filename / page).resolve()
    if path.parent.parent != pages_dir().resolve() or path.suffix != ".jpg" or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, headers={"Cache-Control": "private, max-age=31536000, immutable"})
