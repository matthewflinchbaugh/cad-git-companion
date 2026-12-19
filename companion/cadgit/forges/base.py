"""What every git platform connector provides.

The app talks to one `Forge`. Each connector (Gitea/Forgejo, GitHub, GitLab, plain git) implements the
methods below and returns data in the shapes documented here, so the rest of the app never needs to
know which platform it is on. Shapes follow Gitea's API, the first platform supported.
"""
from __future__ import annotations

from dataclasses import dataclass

import requests


class ForgeError(Exception):
    pass


@dataclass
class Repo:
    full_name: str          # owner/name (GitLab: full namespace path, e.g. group/sub/name)
    owner: str              # first part shown as the group (GitLab: the namespace path)
    name: str
    description: str
    fork: bool
    parent: str | None      # full_name of the repo this is a fork of
    clone_url: str          # https clone URL (or whatever the user configured, for plain git)
    html_url: str
    private: bool
    updated: str
    owner_is_org: bool
    default_branch: str = "main"


# Features a connector may lack. The UI hides what isn't there.
FORKS, PULLS, APPROVALS, CREATE, BROWSE_REMOTE = "forks", "pulls", "approvals", "create", "browse_remote"


class Forge:
    kind = "base"
    label = "Git server"
    features: frozenset[str] = frozenset()

    def __init__(self, server: str, token: str | None, **options):
        self.server = (server or "").rstrip("/")
        self.token = token
        self.login = ""
        self.options = options

    def has(self, feature: str) -> bool:
        return feature in self.features

    # --- account ------------------------------------------------------------------------
    def me(self) -> dict:
        """{login, full_name, email}. Also sets self.login."""
        raise NotImplementedError

    def all_orgs(self) -> list[dict]:
        """Groups/organisations the user can see: [{username}] (GitLab: group full_path)."""
        return []

    # --- repos --------------------------------------------------------------------------
    def repos_visible(self) -> list[Repo]:
        raise NotImplementedError

    def create_repo(self, name: str, description: str = "", org: str | None = None, private: bool = False) -> Repo:
        raise ForgeError(f"{self.label} can't create projects from here.")

    def fork(self, full_name: str, org: str | None = None, name: str | None = None) -> Repo:
        raise ForgeError(f"{self.label} has no forks.")

    def blob(self, full_name: str, sha: str) -> bytes | None:
        """The raw bytes of a git blob (for a large file: its small LFS pointer). None when not supported."""
        return None

    def tree(self, full_name: str, ref: str = "main") -> list[dict]:
        """Every file at ref: [{path, size, type: "blob", sha}] (sha = git blob id). [] for an empty repo."""
        return []

    def raw(self, full_name: str, path: str, ref: str) -> bytes:
        """A file's bytes at ref with large-file storage resolved."""
        raise ForgeError(f"{self.label} can't fetch files without downloading the project.")

    # --- forks and change requests ------------------------------------------------------
    def create_pull(self, base_full: str, head_full: str, title: str, body: str = "", branch: str = "main") -> dict:
        """Offer a fork's branch to its parent. Returns a pull dict (see `pull`)."""
        raise ForgeError(f"{self.label} has no pull requests.")

    def can_push(self, full_name: str, branch: str = "main") -> bool:
        """False when the branch is protected for this user (saves then need approval)."""
        return True

    def can_approve(self, full_name: str) -> bool:
        """Whether this user may approve and merge others' change requests in this repo (a UI hint only;
        the server enforces its own rules)."""
        return False

    def pulls(self, full_name: str, state: str = "open") -> list[dict]:
        return []

    def pull(self, full_name: str, number: int) -> dict:
        """{number, title, body, state: "open"|"closed", html_url, created_at, updated_at, mergeable,
            user: {login}, head: {ref, sha, repo: {full_name}}, base: {sha}, merge_base}"""
        raise ForgeError(f"{self.label} has no pull requests.")

    def open_pull_from(self, full_name: str, head_branch: str) -> dict | None:
        for p in self.pulls(full_name, "open"):
            if p.get("head", {}).get("ref") == head_branch and p.get("head", {}).get("repo", {}).get("full_name") == full_name:
                return p
        return None

    def create_branch_pull(self, full_name: str, head_branch: str, title: str, body: str) -> dict:
        raise ForgeError(f"{self.label} has no pull requests.")

    def edit_pull(self, full_name: str, number: int, **fields) -> dict:
        """fields: body=..., state="closed"."""
        raise ForgeError(f"{self.label} has no pull requests.")

    def pull_files(self, full_name: str, number: int) -> list[dict]:
        """[{filename, status, previous_filename}]"""
        return []

    def pull_reviews(self, full_name: str, number: int) -> list[dict]:
        """[{state: "APPROVED"|"REQUEST_CHANGES"|"COMMENT", body, user: {login}, commit_id, dismissed}]"""
        return []

    def review(self, full_name: str, number: int, event: str, body: str = "") -> dict:
        """event: APPROVED | REQUEST_CHANGES | COMMENT"""
        raise ForgeError(f"{self.label} has no reviews.")

    def merge(self, full_name: str, number: int, title: str, message: str = "", force: bool = False) -> None:
        raise ForgeError(f"{self.label} has no pull requests.")

    def comment(self, full_name: str, number: int, body: str) -> None:
        pass

    # --- file locks (Git LFS lock API: the same on every platform) ------------------------
    def lfs_auth(self) -> tuple[str, str]:
        """Basic-auth pair for git and the LFS API."""
        return (self.login or "token", self.token or "")

    def lfs_url(self, full_name: str) -> str:
        return f"{self.server}/{full_name}.git/info/lfs"

    def locks(self, full_name: str) -> list[dict]:
        """[{path, owner, locked_at}]"""
        if not self.token:
            return []
        try:
            r = requests.get(f"{self.lfs_url(full_name)}/locks", headers={"Accept": "application/vnd.git-lfs+json"},
                             auth=self.lfs_auth(), timeout=20)
            if r.status_code != 200:
                return []
            return [{"path": l["path"], "owner": (l.get("owner") or {}).get("name", ""), "locked_at": l.get("locked_at", ""),
                     "id": str(l.get("id", ""))} for l in r.json().get("locks", [])]
        except (requests.RequestException, ValueError):
            return []

    def force_unlock(self, full_name: str, lock_id: str) -> None:
        """Release anyone's lock (the server decides whether you may)."""
        try:
            r = requests.post(f"{self.lfs_url(full_name)}/locks/{lock_id}/unlock", auth=self.lfs_auth(), timeout=20,
                              headers={"Accept": "application/vnd.git-lfs+json",
                                       "Content-Type": "application/vnd.git-lfs+json"}, json={"force": True})
        except requests.RequestException as e:
            raise ForgeError(f"Can't reach {self.server}: {e}") from e
        if r.status_code not in (200, 201):
            raise ForgeError(f"Unlock refused ({r.status_code}): {r.text[:150]}")
