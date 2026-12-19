"""Any git server (with Git LFS for big files): you list the repo addresses yourself.

No web API, so no forks, pull requests or approvals; everything else (download, save, lock, preview) works."""
from __future__ import annotations

import getpass
import subprocess
from urllib.parse import urlparse

from .base import Forge, ForgeError, Repo


def _split(url: str) -> tuple[str, str, str]:
    """(full_name, owner, name) from a clone URL: https://host/a/b/c.git or git@host:a/b.git."""
    if "://" in url:
        path = urlparse(url).path
    else:   # scp-like ssh: user@host:path
        path = url.split(":", 1)[-1]
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    name = parts[-1] or "repo"
    owner = "/".join(parts[:-1]) or (urlparse(url).hostname if "://" in url else url.split("@")[-1].split(":")[0]) or "git"
    return f"{owner}/{name}", owner, name


class PlainGit(Forge):
    kind = "plain"
    label = "Plain git server"
    features = frozenset()

    def __init__(self, server: str, token: str | None, **options):
        super().__init__(server, token, **options)
        self.urls: list[str] = [u.strip() for u in options.get("repos", []) if u.strip()]
        self._by_full: dict[str, str] = {}

    def me(self) -> dict:
        login = (self.options.get("username") or "").strip() or getpass.getuser()

        def cfg(key):
            try:
                return subprocess.run(["git", "config", "--global", key], capture_output=True, text=True).stdout.strip()
            except OSError:
                return ""
        self.login = login
        return {"login": login, "full_name": cfg("user.name") or login, "email": cfg("user.email") or None}

    def repos_visible(self) -> list[Repo]:
        out = []
        for u in self.urls:
            full, owner, name = _split(u)
            self._by_full[full] = u
            web = u[:-4] if u.endswith(".git") and u.startswith("http") else ""
            out.append(Repo(full_name=full, owner=owner, name=name, description="", fork=False, parent=None,
                            clone_url=u, html_url=web, private=True, updated="", owner_is_org=False))
        if not out:
            raise ForgeError("No repositories listed yet. Add their addresses in Settings.")
        return out

    def lfs_auth(self) -> tuple[str, str]:
        return ((self.options.get("username") or self.login or "git"), self.token or "")

    def lfs_url(self, full_name: str) -> str:
        u = self._by_full.get(full_name, "")
        if not u.startswith("http"):
            return ""   # ssh remotes: git-lfs handles locks itself over ssh
        return (u if u.endswith(".git") else u + ".git") + "/info/lfs"

    def locks(self, full_name: str) -> list[dict]:
        return super().locks(full_name) if self.lfs_url(full_name) else []
