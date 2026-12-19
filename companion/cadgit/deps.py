"""First-run check for the programs the companion needs, and offers to install what's missing."""
from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass, field

from .gitops import _extend_path, _no_window, find_git
from .preview import find_solidcraft_cli

SOLIDCRAFT_DOWNLOAD = "https://github.com/tangency-labs/solidcraft/releases/latest"
GIT_DOWNLOAD = "https://git-scm.com/downloads"


@dataclass
class Missing:
    name: str
    why: str
    required: bool
    commands: list[list[str]] = field(default_factory=list)   # run in order; empty = open url instead
    url: str = ""
    admin: bool = False   # needs an administrator password / prompt


def _has_lfs() -> bool:
    if not find_git():
        return False
    r = subprocess.run(["git", "lfs", "version"], capture_output=True, text=True, **_no_window())
    return r.returncode == 0


def _linux_pm() -> tuple[str, list[str]] | None:
    for pm, cmd in (("apt-get", ["apt-get", "install", "-y"]), ("dnf", ["dnf", "install", "-y"]),
                    ("zypper", ["zypper", "--non-interactive", "install"]), ("pacman", ["pacman", "-S", "--noconfirm"])):
        if shutil.which(pm):
            return pm, cmd
    return None


def _root(cmd: list[str]) -> list[str]:
    """Run as root through the desktop's password prompt (pkexec), else sudo."""
    return (["pkexec"] if shutil.which("pkexec") else ["sudo"]) + cmd


def missing() -> list[Missing]:
    out: list[Missing] = []
    git, lfs = bool(find_git()), _has_lfs()
    if not git or not lfs:
        pkgs = ([] if git else ["git"]) + ["git-lfs"]
        name = "Git and Git LFS" if not git else "Git LFS"
        m = Missing(name, "needed to download and save projects", True, url=GIT_DOWNLOAD)
        if sys.platform == "win32" and shutil.which("winget"):
            # Git for Windows includes Git LFS
            m.commands = [["winget", "install", "--id", "Git.Git", "-e", "--silent",
                           "--accept-package-agreements", "--accept-source-agreements"]]
        elif sys.platform == "darwin":
            brew = shutil.which("brew") or next((p for p in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew")
                                                if shutil.which(p)), None)
            if brew:
                m.commands = [[brew, "install", *pkgs]]
            elif not git:
                m.commands = [["xcode-select", "--install"]]   # Apple's Git; LFS still needs a second step
        elif sys.platform.startswith("linux"):
            pm = _linux_pm()
            if pm:
                m.commands = [_root(pm[1] + pkgs)]
                m.admin = True
        out.append(m)
    if not find_solidcraft_cli():
        m = Missing("SolidCraft", "needed to open files and draw previews", False, url=SOLIDCRAFT_DOWNLOAD)
        if sys.platform == "win32" and shutil.which("winget"):
            m.commands = [["winget", "install", "--id", "bherbruck.SolidCraft", "-e", "--silent",
                           "--accept-package-agreements", "--accept-source-agreements"]]
        elif sys.platform == "darwin" and (shutil.which("brew") or shutil.which("/opt/homebrew/bin/brew")):
            m.commands = [[shutil.which("brew") or "/opt/homebrew/bin/brew", "install", "--cask", "solidcraft"]]
        out.append(m)
    return out


def install(m: Missing) -> tuple[bool, str]:
    """Run a Missing's commands. Returns (ok, output tail)."""
    log = []
    for cmd in m.commands:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, **_no_window())
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, str(e)
        log.append((r.stdout or "") + (r.stderr or ""))
        if r.returncode != 0:
            return False, "\n".join(log)[-1500:]
    _extend_path()   # pick up a program that was just installed
    if m.name.startswith("Git") and find_git():
        subprocess.run(["git", "lfs", "install"], capture_output=True, **_no_window())
    return True, "\n".join(log)[-1500:]
