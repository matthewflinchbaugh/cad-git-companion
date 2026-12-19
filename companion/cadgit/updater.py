"""Keeps the app itself up to date.

Looks for a newer release, downloads the build for this computer, checks it starts, then swaps it in
place of the running app and starts it again. Works for the packaged app only (not when run from
source). The release source is set per app in config.UPDATE_SOURCE.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import requests

from . import __version__
from .config import APP_NAME, UPDATE_SOURCE, config_dir


class UpdateError(Exception):
    pass


def _ver(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", s)[:3]) or (0,)


def packaged() -> bool:
    return bool(getattr(sys, "frozen", False))


def install_root() -> Path:
    """The folder (or .app bundle on macOS) that a release archive replaces."""
    exe = Path(sys.executable).resolve()
    if sys.platform == "darwin":
        return exe.parents[2]          # X.app/Contents/MacOS/X -> X.app
    return exe.parent                  # PyInstaller one-folder build


def _asset_suffix() -> str:
    m = platform.machine().lower()
    m = {"amd64": "x86_64", "aarch64": "arm64"}.get(m, m)
    if sys.platform == "win32":
        return "-windows.zip"
    if sys.platform == "darwin":
        return f"-macos-{m}.zip"
    return f"-linux-{m}.tar.gz"


def latest(token: str | None = None) -> dict | None:
    """The newest release if it is newer than this app and has a build for this computer:
    {version, url, name, notes}. None when up to date."""
    src = UPDATE_SOURCE
    headers = {"Accept": "application/json"}
    if src["kind"] == "gitea":
        url = f"{src['server']}/api/v1/repos/{src['repo']}/releases/latest"
        if token:
            headers["Authorization"] = f"token {token}"
    else:
        url = f"https://api.github.com/repos/{src['repo']}/releases/latest"
    try:
        r = requests.get(url, headers=headers, timeout=20)
    except requests.RequestException as e:
        raise UpdateError(f"Can't reach the update server: {e}") from e
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        raise UpdateError(f"Update check failed ({r.status_code})")
    d = r.json()
    tag = d.get("tag_name", "")
    current = os.environ.get("APP_UPDATE_PRETEND_VERSION") or __version__   # for testing an update in place
    if _ver(tag) <= _ver(current):
        return None
    suffix = _asset_suffix()
    asset = next((a for a in d.get("assets", []) if a["name"].endswith(suffix)), None)
    if not asset:
        return None   # the build for this computer isn't uploaded yet; try again later
    return {"version": tag.lstrip("v"), "url": asset["browser_download_url"], "name": asset["name"],
            "notes": d.get("body") or "", "auth": src["kind"] == "gitea"}


def download(rel: dict, token: str | None = None) -> Path:
    """Download and unpack a release; check the new app starts and reports the right version.
    Returns the unpacked app (folder or .app bundle)."""
    work = config_dir() / "updates" / rel["version"]
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    archive = work / rel["name"]
    headers = {"Authorization": f"token {token}"} if rel.get("auth") and token else {}
    try:
        with requests.get(rel["url"], headers=headers, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(archive, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
    except requests.RequestException as e:
        raise UpdateError(f"Download failed: {e}") from e
    out = work / "new"
    out.mkdir()
    if sys.platform == "darwin":
        # ditto keeps the bundle's symlinks and permissions
        subprocess.run(["ditto", "-x", "-k", str(archive), str(out)], check=True)
    elif archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.namelist():
                if m.startswith("/") or ".." in Path(m).parts:
                    raise UpdateError("The download has unsafe file names.")
            z.extractall(out)
    else:
        with tarfile.open(archive) as t:
            t.extractall(out, filter="data")
    archive.unlink()
    tops = [p for p in out.iterdir() if not p.name.startswith(".")]
    if len(tops) != 1:
        raise UpdateError("The download isn't laid out as expected.")
    new = tops[0]
    exe = _exe_in(new)
    if not exe.exists():
        raise UpdateError("The download has no app in it.")
    if sys.platform != "win32":
        exe.chmod(exe.stat().st_mode | 0o111)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    try:
        got = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=120, env=env).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"The new version didn't start: {e}") from e
    if rel["version"] not in got:
        raise UpdateError(f"The new version reported {got.strip()[:60]!r}, not {rel['version']}.")
    return new


def _exe_in(root: Path) -> Path:
    if sys.platform == "darwin":
        return root / "Contents" / "MacOS" / root.stem
    if sys.platform == "win32":
        return root / f"{root.name}.exe"
    return root / root.name


def apply(new: Path) -> None:
    """Start a small helper that waits for this app to close, swaps the new version in and starts it.
    The caller quits the app straight after."""
    target = install_root()
    if not os.access(target.parent, os.W_OK):
        raise UpdateError(f"Can't replace the app in {target.parent} (no permission). "
                          f"The new version is ready in {new}.")
    pid = os.getpid()
    tmp = Path(tempfile.mkdtemp(prefix="app-update-"))
    if sys.platform == "win32":
        script = tmp / "update.cmd"
        log = tmp / "update.log"
        script.write_text(f'''@echo off
echo start %date% %time% > "{log}"
:wait
tasklist /FI "PID eq {pid}" /NH 2>nul | find " {pid} " >nul && (ping -n 2 127.0.0.1 >nul & goto wait)
echo app closed %time% >> "{log}"
robocopy "{new}" "{target}" /MIR /R:5 /W:2 /NFL /NDL /NJH /NJS >> "{log}" 2>&1
echo robocopy exit %errorlevel% >> "{log}"
start "" "{_exe_in(target)}"
rmdir /s /q "{new.parent.parent}"
echo done %time% >> "{log}"
''', "utf-8")
        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB: keeps running after the app exits
        flags = 0x08000000 | 0x00000200 | 0x01000000
        try:
            subprocess.Popen(["cmd", "/c", str(script)], creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:   # breakaway not allowed in this job: start without it
            subprocess.Popen(["cmd", "/c", str(script)], creationflags=flags & ~0x01000000, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        script = tmp / "update.sh"
        relaunch = f'open "{target}"' if sys.platform == "darwin" else f'nohup "{_exe_in(target)}" >/dev/null 2>&1 &'
        script.write_text(f'''#!/bin/sh
while kill -0 {pid} 2>/dev/null; do sleep 1; done
old="{target}.old-$$"
mv "{target}" "$old" && mv "{new}" "{target}" && rm -rf "$old" || {{ [ -e "{target}" ] || mv "$old" "{target}"; }}
{relaunch}
rm -rf "{new.parent.parent}" "{tmp}"
''', "utf-8")
        script.chmod(0o755)
        subprocess.Popen(["/bin/sh", str(script)], start_new_session=True, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run_cli(token: str | None) -> int:
    """--update: check, download and install without opening the window (for testing, or IT scripts)."""
    try:
        rel = latest(token)
        if not rel:
            print(f"{describe()} is up to date.")
            return 0
        new = download(rel, token)
        apply(new)
        print(f"Installing {rel['version']}; the app starts again when this exits.")
        return 0
    except UpdateError as e:
        print(f"Update failed: {e}")
        return 1


def describe() -> str:
    return f"{APP_NAME} {__version__}"
