"""PDF-Seiten als Bilder, damit der Player mehrseitige Dokumente durchblättern kann.

Die Bilder sind ein Zwischenspeicher unter ``pdf-pages/`` im Datenverzeichnis. Jedes Gerät
erzeugt sie selbst mit ``pdftoppm`` (Paket poppler-utils); sie werden weder synchronisiert
noch gesichert. Ohne ``pdftoppm`` zeigt der Player das PDF wie bisher im Browser.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .database import data_dir, media_dir

# shortcut: feste Obergrenze je Dokument; längere PDFs zeigen nur die ersten Seiten.
MAX_PAGES = 100
RENDER_TIMEOUT = 120
_lock = threading.Lock()
_failed: set[str] = set()


def pages_dir() -> Path:
    return data_dir() / "pdf-pages"


def _rendered(folder: Path) -> list[str]:
    # pdftoppm füllt die Seitennummern mit Nullen auf, die Sortierung stimmt also.
    return sorted(path.name for path in folder.glob("page-*.jpg"))


def _render(source: Path, folder: Path) -> None:
    pages_dir().mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".render-", dir=pages_dir()) as temporary:
        output = Path(temporary) / "out"
        output.mkdir()
        subprocess.run(
            ["pdftoppm", "-jpeg", "-scale-to", "1920", "-l", str(MAX_PAGES), str(source), str(output / "page")],
            check=True, capture_output=True, timeout=RENDER_TIMEOUT,
        )
        output.replace(folder)


def page_names(filename: str) -> list[str]:
    """Seitenbilder eines PDFs aus dem Medienordner; leer, wenn es sich nicht rendern lässt."""
    folder = pages_dir() / filename
    with _lock:
        if not folder.is_dir():
            source = media_dir() / filename
            if filename in _failed or not source.is_file() or not shutil.which("pdftoppm"):
                return []
            try:
                _render(source, folder)
            except (OSError, subprocess.SubprocessError):
                _failed.add(filename)  # nicht bei jeder Abfrage des Players neu versuchen
                logging.getLogger("uvicorn.error").exception("PDF %s ließ sich nicht rendern", filename)
                return []
        return _rendered(folder)


def prune() -> None:
    """Entfernt Seitenbilder gelöschter Dokumente."""
    if not pages_dir().is_dir():
        return
    with _lock:
        for folder in pages_dir().iterdir():
            if not (media_dir() / folder.name).is_file():
                shutil.rmtree(folder, ignore_errors=True)


def expand(items: list[dict]) -> list[dict]:
    """Ersetzt jedes PDF durch eine Bildfolie je Seite; die Anzeigedauer gilt je Seite."""
    result: list[dict] = []
    for item in items:
        filename = Path(item["source"]).name if item["kind"] == "pdf" else ""
        names = page_names(filename) if filename else []
        if not names:
            result.append(item)
            continue
        result.extend(
            {**item, "kind": "image", "source": f"/pdf-pages/{filename}/{name}", "page": number}
            for number, name in enumerate(names, start=1)
        )
    return result
