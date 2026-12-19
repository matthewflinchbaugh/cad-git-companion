"""Settings, paths and the stored access token, the same on Windows, macOS and Linux."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "CAD Git Companion"
# where the app looks for newer versions of itself (updater.py)
UPDATE_SOURCE = {"kind": "github", "repo": "matthewflinchbaugh/cad-git-companion"}
APP_ID = "cad-git-companion"
DEFAULT_SERVER = ""
KEYRING_SERVICE = APP_ID

# Files the library treats as CAD data: a save of one of these asks for a comment.
CAD_SUFFIXES = {".sc", ".solidcraft", ".step", ".stp", ".f3d", ".f3z", ".stl", ".3mf", ".iges", ".igs",
                ".dxf", ".dwg", ".svg"}

_LFS_LOCKABLE = (".sc", ".solidcraft", ".step", ".stp", ".f3d", ".f3z", ".stl", ".3mf", ".iges", ".igs",
                 ".dxf", ".dwg")

# Written into every repo the app creates, so CAD files go to LFS and can be locked.
# SVG stays plain text (readable diffs) but is lockable; patterns are case-insensitive via [Ss][Tt]... forms.
def _ci(ext: str) -> str:
    return "*." + "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in ext.lstrip("."))


GITATTRIBUTES = "\n".join(
    [f"{_ci(e)} filter=lfs diff=lfs merge=lfs -text lockable" for e in _LFS_LOCKABLE]
    + [f"{_ci(e)} filter=lfs diff=lfs merge=lfs -text" for e in (".pdf", ".png", ".jpg")]
    + [f"{_ci('.svg')} text lockable"]
) + "\n"


# STEP is the master: everyone opens and saves the .step. Native files (.sc, .f3d) are not shared,
# except the originals kept read-only in _reference/ (moved there when the library switched to STEP).
MASTER_SUFFIXES = {".step", ".stp"}
NATIVE_SUFFIXES = {".sc", ".solidcraft", ".f3d", ".f3z"}
REFERENCE_DIR = "_reference"
GITIGNORE = """# STEP is the master copy everyone edits. SolidCraft and Fusion files stay on your own computer;
# the original native files are kept read-only in _reference/.
""" + "\n".join(_ci(e) for e in sorted(NATIVE_SUFFIXES)) + f"\n!/{REFERENCE_DIR}/**\n"


def is_reference(rel: str) -> bool:
    return rel.replace("\\", "/").split("/", 1)[0] == REFERENCE_DIR


def is_native(rel: str) -> bool:
    return Path(rel).suffix.lower() in NATIVE_SUFFIXES


def config_dir() -> Path:
    if os.environ.get("CADGIT_CONFIG_DIR"):   # tests and portable installs
        d = Path(os.environ["CADGIT_CONFIG_DIR"])
        d.mkdir(parents=True, exist_ok=True)
        return d
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_ID
    d.mkdir(parents=True, exist_ok=True)
    return d


def solidcraft_control_dir() -> Path:
    """Where SolidCraft writes current.port and PORT.token (docs/control-protocol.md)."""
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "SolidCraft" / "control"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SolidCraft" / "control"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "solidcraft" / "control"


@dataclass
class Settings:
    kind: str = "gitea"              # gitea | github | gitlab | plain  (see forges.KINDS)
    server: str = DEFAULT_SERVER
    username: str = ""
    options: dict = field(default_factory=dict)   # per platform: approver_team (gitea), repos (plain)
    accounts: list = field(default_factory=list)  # saved accounts: [{kind, server, username, options}]
    library: str = str(Path.home() / "CAD Library")
    export_step_on_commit: bool = True
    ask_on_save: bool = True
    lock_on_open: bool = True
    auto_pull_on_open: bool = True
    extra: dict = field(default_factory=dict)

    def account_key(self) -> str:
        return f"{self.kind}|{self.server}|{self.username}"

    def remember_account(self) -> None:
        acct = {"kind": self.kind, "server": self.server, "username": self.username, "options": self.options}
        self.accounts = [a for a in self.accounts
                         if (a.get("kind"), a.get("server"), a.get("username")) != (self.kind, self.server, self.username)]
        self.accounts.insert(0, acct)

    @property
    def library_path(self) -> Path:
        return Path(self.library).expanduser()

    @property
    def bridge_path(self) -> Path:
        return self.library_path / "_bridge"

    @classmethod
    def load(cls) -> "Settings":
        f = config_dir() / "settings.json"
        if f.exists():
            try:
                data = json.loads(f.read_text("utf-8"))
                known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
                return cls(**known)
            except (ValueError, TypeError):
                pass
        return cls()

    def save(self) -> None:
        f = config_dir() / "settings.json"
        f.write_text(json.dumps(asdict(self), indent=2), "utf-8")


# --- token storage: the OS keychain when available, else a user-only file ---------------------

def _token_file() -> Path:
    return config_dir() / "token"


def _use_keyring() -> bool:
    return not os.environ.get("CADGIT_CONFIG_DIR")


def get_token(username: str) -> str | None:
    try:
        if not _use_keyring():
            raise RuntimeError
        import keyring
        t = keyring.get_password(KEYRING_SERVICE, username or "default")
        if t:
            return t
    except Exception:
        pass
    f = _token_file()
    return f.read_text("utf-8").strip() if f.exists() else None


def set_token(username: str, token: str) -> None:
    try:
        if not _use_keyring():
            raise RuntimeError
        import keyring
        keyring.set_password(KEYRING_SERVICE, username or "default", token)
        _token_file().unlink(missing_ok=True)
        return
    except Exception:
        pass
    f = _token_file()
    f.write_text(token, "utf-8")
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass


def clear_token(username: str) -> None:
    try:
        import keyring
        keyring.delete_password(KEYRING_SERVICE, username or "default")
    except Exception:
        pass
    _token_file().unlink(missing_ok=True)
