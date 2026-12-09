"""Comprobación y aplicación de actualizaciones desde GitHub Releases.
Solo se instala una versión si el usuario lo acepta y si su huella SHA-256 coincide."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.request

from PySide6.QtCore import QThread, Signal

from version import APP_VERSION, UPDATE_REPO

EXE_ASSET = "PDFLigero.exe"
UA = f"PDFLigero/{APP_VERSION}"


def parse_version(v: str) -> tuple:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:4]) or (0,)


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def latest_release(repo: str = UPDATE_REPO, timeout=10) -> dict | None:
    if not repo:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    assets = {a["name"]: a for a in data.get("assets", [])}
    if EXE_ASSET not in assets:
        return None
    return {
        "version": data.get("tag_name", "").lstrip("v"),
        "notes": data.get("body") or "",
        "url": assets[EXE_ASSET]["browser_download_url"],
        "size": assets[EXE_ASSET].get("size", 0),
        "sha_url": assets.get(EXE_ASSET + ".sha256", {}).get("browser_download_url"),
        "page": data.get("html_url", ""),
    }


def newer_available(info: dict | None) -> bool:
    return bool(info) and parse_version(info["version"]) > parse_version(APP_VERSION)


def download(info: dict, progress=None) -> str:
    """Descarga el .exe nuevo junto al actual y verifica el SHA-256. Devuelve la ruta."""
    if not info.get("sha_url"):
        raise RuntimeError("La versión publicada no incluye huella SHA-256; no se instalará por seguridad.")
    req = urllib.request.Request(info["sha_url"], headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        expected = r.read().decode().split()[0].strip().lower()
    target_dir = os.path.dirname(sys.executable) if is_frozen() else tempfile.gettempdir()
    dest = os.path.join(target_dir, "PDFLigero.new.exe")
    h = hashlib.sha256()
    req = urllib.request.Request(info["url"], headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or info.get("size") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if progress and not progress(done, total):
                f.close()
                os.remove(dest)
                raise InterruptedError("Descarga cancelada")
    if h.hexdigest().lower() != expected:
        os.remove(dest)
        raise RuntimeError("La huella SHA-256 no coincide: el archivo descargado se ha descartado.")
    return dest


def install_and_restart(new_exe: str, args: list[str] | None = None):
    """Windows permite renombrar un .exe en ejecución: se aparta el actual y se pone el nuevo."""
    import subprocess
    cur = sys.executable
    old = cur + ".old"
    try:
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        pass
    os.replace(cur, old)
    try:
        os.replace(new_exe, cur)
    except OSError:
        os.replace(old, cur)  # revertir
        raise
    subprocess.Popen([cur] + (args or []), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


def cleanup_old():
    if is_frozen():
        old = sys.executable + ".old"
        try:
            if os.path.exists(old):
                os.remove(old)
        except OSError:
            pass


class UpdateChecker(QThread):
    found = Signal(dict)
    failed = Signal(str)
    nothing = Signal()

    def run(self):
        try:
            info = latest_release()
        except Exception as ex:
            self.failed.emit(str(ex))
            return
        if newer_available(info):
            self.found.emit(info)
        else:
            self.nothing.emit()
