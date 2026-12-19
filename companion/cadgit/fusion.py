"""Fusion (Autodesk Fusion / Fusion 360) support: install the CAD Library add-in, ask it to open a file,
and start Fusion. Fusion runs on Windows and macOS only."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ADDIN = "CADLibrary"


def _autodesk_dirs() -> tuple[Path, Path] | None:
    """(webdeploy folder that holds Fusion itself, AddIns folder)."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Autodesk"
        return base / "webdeploy" / "production", base / "Autodesk Fusion 360" / "API" / "AddIns"
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        roaming = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return local / "Autodesk" / "webdeploy" / "production", roaming / "Autodesk" / "Autodesk Fusion 360" / "API" / "AddIns"
    return None


def installed() -> bool:
    d = _autodesk_dirs()
    return bool(d and d[0].is_dir() and any(d[0].iterdir()))


def _addin_source() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    for p in (base / "sgit" / "fusion_addin" / ADDIN, base / "cadgit" / "fusion_addin" / ADDIN,
              Path(__file__).resolve().parent / "fusion_addin" / ADDIN):
        if p.is_dir():
            return p
    raise FileNotFoundError("The Fusion add-in isn't packaged with this app.")


def ensure_addin(library: Path) -> str:
    """Install the add-in, or update it, and point it at the library. Returns what changed ("" = nothing)."""
    d = _autodesk_dirs()
    if not d or not installed():
        return ""
    src, dest = _addin_source(), d[1] / ADDIN
    dest.mkdir(parents=True, exist_ok=True)
    changed = []
    for f in src.iterdir():
        if f.is_file() and f.suffix in (".py", ".manifest"):
            t = dest / f.name
            if not t.exists() or t.read_bytes() != f.read_bytes():
                shutil.copy2(f, t)
                changed.append(f.name)
    cfg = dest / "config.json"
    want = {"library": str(library)}
    try:
        have = json.loads(cfg.read_text("utf-8"))
    except (OSError, ValueError):
        have = {}
    if have != want:
        cfg.write_text(json.dumps(want, indent=1), "utf-8")
        changed.append("config.json")
    return ", ".join(changed)


def running() -> bool:
    try:
        if sys.platform == "darwin":
            return subprocess.run(["pgrep", "-f", "Autodesk Fusion.app/Contents/MacOS"], capture_output=True).returncode == 0
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Fusion360.exe", "/NH"], capture_output=True, text=True,
                                 creationflags=0x08000000).stdout
            return "Fusion360.exe" in out
    except OSError:
        pass
    return False


def launch() -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-a", "Autodesk Fusion"])
        return
    d = _autodesk_dirs()
    if sys.platform == "win32" and d:
        cands = sorted(d[0].glob("*/FusionLauncher.exe"), key=lambda p: p.stat().st_mtime, reverse=True) or \
            sorted(d[0].glob("*/Fusion360.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
        if cands:
            subprocess.Popen([str(cands[0])], creationflags=0x00000008)
            return
    raise OSError("Fusion isn't installed on this computer.")


def request_open(library: Path, path: Path) -> None:
    """Ask the add-in to open a file (it picks requests up every 2 seconds while Fusion runs)."""
    q = library / "_bridge" / "fusion"
    q.mkdir(parents=True, exist_ok=True)
    tmp = q / f".{time.time_ns()}.tmp"
    tmp.write_text(json.dumps({"path": str(path)}), "utf-8")
    tmp.replace(q / f"{time.time_ns()}.open.json")
