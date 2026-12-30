"""Einblendung, PDF-Seiten und robuste Wartung/Sicherung."""

import asyncio
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from open_signage import backup, main, pdf_pages
from open_signage.database import initialize, media_dir
from open_signage.main import app

from helpers import VALID_PNG


def login(client):
    assert client.post("/api/system/login", json={"password": "open-signage"}).status_code == 200


def test_maintenance_errors_are_logged_not_raised():
    def full_disk():
        raise OSError("kein Platz")

    asyncio.run(main.run_safely(full_disk))


def test_server_starts_when_automatic_backup_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))

    def automatic_backup_if_due():
        raise OSError("voll")

    monkeypatch.setattr(main, "automatic_backup_if_due", automatic_backup_if_due)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200


def test_aborted_backup_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    initialize()

    def fail(*args, **kwargs):
        raise OSError("voll")

    monkeypatch.setattr(zipfile.ZipFile, "writestr", fail)
    with pytest.raises(OSError):
        backup.create_backup(automatic=True)
    assert list(backup.backup_dir().iterdir()) == []


def test_overlay_is_saved_and_delivered_to_player(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        assert client.put("/api/overlay", json={"clock": True}).status_code == 401
        login(client)
        saved = client.put("/api/overlay", json={"clock": True, "countdown_to": "2030-01-01T10:00"}).json()
        assert saved["countdown_to"].startswith("2030-01-01T10:00:00") and len(saved["countdown_to"]) > 19
        client.get("/api/player/bootstrap")
        assert client.get("/api/player/config").json()["overlay"] == saved
        assert client.put("/api/overlay", json={"position": "mitte"}).status_code == 422


def test_pdf_is_delivered_as_one_slide_per_page(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))

    def fake_pdftoppm(command, **kwargs):
        for number in (1, 2):
            Path(f"{command[-1]}-{number}.jpg").write_bytes(VALID_PNG)

    monkeypatch.setattr(shutil, "which", lambda name: name)
    monkeypatch.setattr(subprocess, "run", fake_pdftoppm)
    with TestClient(app) as client:
        (media_dir() / "doc.pdf").write_bytes(b"%PDF-1.4")
        item = {"id": 7, "kind": "pdf", "source": "/media/doc.pdf", "duration_seconds": 5}
        pages = pdf_pages.expand([item])
        assert [(page["id"], page["page"], page["kind"]) for page in pages] == [(7, 1, "image"), (7, 2, "image")]
        assert client.get(pages[0]["source"]).status_code == 200
        assert client.get("/pdf-pages/%2E%2E/doc.pdf").status_code == 404
        (media_dir() / "doc.pdf").unlink()
        pdf_pages.prune()
        assert client.get(pages[0]["source"]).status_code == 404


def test_pdf_stays_a_pdf_without_pdftoppm(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_SIGNAGE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(shutil, "which", lambda name: None)
    (media_dir() / "doc.pdf").write_bytes(b"%PDF-1.4")
    item = {"id": 1, "kind": "pdf", "source": "/media/doc.pdf"}
    assert pdf_pages.expand([item]) == [item]
