"""Gitea and Forgejo (same API)."""
from __future__ import annotations

from urllib.parse import quote

import requests

from .base import APPROVALS, BROWSE_REMOTE, CREATE, FORKS, PULLS, Forge, ForgeError, Repo


GiteaError = ForgeError


def _repo(d: dict) -> Repo:
    parent = d.get("parent") or None
    return Repo(
        full_name=d["full_name"], owner=d["owner"]["login"], name=d["name"],
        description=d.get("description") or "", fork=bool(d.get("fork")),
        parent=parent["full_name"] if parent else None,
        clone_url=d["clone_url"], html_url=d["html_url"], private=bool(d.get("private")),
        updated=d.get("updated_at") or "", owner_is_org=False, default_branch=d.get("default_branch") or "main",
    )


class Gitea(Forge):
    kind = "gitea"
    label = "Gitea / Forgejo"
    features = frozenset({FORKS, PULLS, APPROVALS, CREATE, BROWSE_REMOTE})

    def __init__(self, server: str, token: str | None, **options):
        super().__init__(server, token, **options)
        self.s = requests.Session()
        if token:
            self.s.headers["Authorization"] = f"token {token}"
        self.s.headers["Accept"] = "application/json"

    # --- plumbing ---
    def _url(self, path: str) -> str:
        return f"{self.server}/api/v1{path}"

    def _req(self, method: str, path: str, **kw):
        try:
            r = self.s.request(method, self._url(path), timeout=30, **kw)
        except requests.RequestException as e:
            raise GiteaError(f"Can't reach {self.server}: {e}") from e
        if r.status_code == 401:
            raise GiteaError("The server refused the access token. Sign in again.")
        if r.status_code >= 400:
            try:
                msg = r.json().get("message") or r.text
            except ValueError:
                msg = r.text
            raise GiteaError(f"{method} {path}: {r.status_code} {msg}".strip())
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    def _paged(self, path: str, params: dict | None = None) -> list:
        out, page = [], 1
        while True:
            p = dict(params or {}, page=page, limit=50)
            batch = self._req("GET", path, params=p)
            if isinstance(batch, dict) and "data" in batch:   # /repos/search
                batch = batch["data"]
            out.extend(batch or [])
            if not batch or len(batch) < 50:
                return out
            page += 1

    # --- account ---
    def me(self) -> dict:
        d = self._req("GET", "/user")
        self.login = d.get("login", "")
        return d

    def version(self) -> str:
        return (self._req("GET", "/version") or {}).get("version", "")

    def orgs(self) -> list[dict]:
        """Orgs the user belongs to (admins see these plus any they can reach through search)."""
        return self._paged("/user/orgs")

    def all_orgs(self) -> list[dict]:
        try:
            return self._paged("/orgs")
        except GiteaError:
            return self.orgs()

    # --- repos ---
    def repos_visible(self) -> list[Repo]:
        """Every repo the user can see: organisation repos, their own, and everyone's forks."""
        data = self._paged("/repos/search", {"sort": "alpha", "order": "asc"})
        return [_repo(d) for d in data]

    def repo(self, full_name: str) -> Repo:
        return _repo(self._req("GET", f"/repos/{full_name}"))

    def forks(self, full_name: str) -> list[Repo]:
        return [_repo(d) for d in self._paged(f"/repos/{full_name}/forks")]

    def create_repo(self, name: str, description: str = "", org: str | None = None, private: bool = False) -> Repo:
        body = {"name": name, "description": description, "private": private, "default_branch": "main", "auto_init": False}
        path = f"/orgs/{quote(org)}/repos" if org else "/user/repos"
        return _repo(self._req("POST", path, json=body))

    def fork(self, full_name: str, org: str | None = None, name: str | None = None) -> Repo:
        body = {}
        if org:
            body["organization"] = org
        if name:
            body["name"] = name
        return _repo(self._req("POST", f"/repos/{full_name}/forks", json=body))

    def blob(self, full_name: str, sha: str) -> bytes | None:
        import base64
        d = self._req("GET", f"/repos/{full_name}/git/blobs/{sha}")
        return base64.b64decode((d or {}).get("content") or "")

    def tree(self, full_name: str, ref: str = "main") -> list[dict]:
        """Every file in the repo at ref: [{path, size, type}]."""
        try:
            d = self._req("GET", f"/repos/{full_name}/git/trees/{quote(ref)}", params={"recursive": "true", "per_page": 10000})
        except GiteaError as e:
            if "404" in str(e) or "409" in str(e):
                return []   # empty repo
            raise
        return [{"path": t["path"], "size": t.get("size", 0), "type": t["type"], "sha": t.get("sha", "")}
                for t in d.get("tree", []) if t["type"] == "blob"]

    def compare(self, base_full: str, head_full: str, branch: str = "main") -> dict:
        """How a fork differs from its parent: {ahead, behind}. Gitea answers from the parent's side."""
        head_owner = head_full.split("/")[0]
        try:
            d = self._req("GET", f"/repos/{base_full}/compare/{branch}...{head_owner}:{branch}")
        except GiteaError:
            return {"ahead": None, "behind": None}
        return {"ahead": d.get("total_commits"), "behind": None}

    def create_pull(self, base_full: str, head_full: str, title: str, body: str = "", branch: str = "main") -> dict:
        head_owner = head_full.split("/")[0]
        payload = {"base": branch, "head": f"{head_owner}:{branch}", "title": title, "body": body}
        return self._req("POST", f"/repos/{base_full}/pulls", json=payload)

    # --- approvals: branches, change requests (pull requests) and reviews ---------------------
    def can_push(self, full_name: str, branch: str = "main") -> bool:
        """Whether this user may push straight to the branch (False when it is protected for them)."""
        try:
            return bool(self._req("GET", f"/repos/{full_name}/branches/{quote(branch, safe='')}").get("user_can_push"))
        except GiteaError as e:
            if ": 404 " not in f"{e} ":
                raise   # couldn't check: never guess that a direct push is fine
            return True   # no such branch yet (an empty repo): the first push makes it

    def my_teams(self) -> list[dict]:
        return self._paged("/user/teams")

    def pulls(self, full_name: str, state: str = "open") -> list[dict]:
        return self._paged(f"/repos/{full_name}/pulls", {"state": state})

    def pull(self, full_name: str, number: int) -> dict:
        return self._req("GET", f"/repos/{full_name}/pulls/{number}")

    def open_pull_from(self, full_name: str, head_branch: str) -> dict | None:
        for p in self.pulls(full_name, "open"):
            if p.get("head", {}).get("ref") == head_branch and p.get("head", {}).get("repo", {}).get("full_name") == full_name:
                return p
        return None

    def create_branch_pull(self, full_name: str, head_branch: str, title: str, body: str) -> dict:
        return self._req("POST", f"/repos/{full_name}/pulls",
                         json={"base": "main", "head": head_branch, "title": title, "body": body})

    def edit_pull(self, full_name: str, number: int, **fields) -> dict:
        return self._req("PATCH", f"/repos/{full_name}/pulls/{number}", json=fields)

    def pull_files(self, full_name: str, number: int) -> list[dict]:
        return self._paged(f"/repos/{full_name}/pulls/{number}/files")

    def pull_reviews(self, full_name: str, number: int) -> list[dict]:
        return self._paged(f"/repos/{full_name}/pulls/{number}/reviews")

    def review(self, full_name: str, number: int, event: str, body: str = "") -> dict:
        """event: APPROVED | REQUEST_CHANGES | COMMENT"""
        return self._req("POST", f"/repos/{full_name}/pulls/{number}/reviews", json={"event": event, "body": body})

    def merge(self, full_name: str, number: int, title: str, message: str = "", force: bool = False) -> None:
        body = {"Do": "merge", "MergeTitleField": title, "MergeMessageField": message}
        if force:
            body["force_merge"] = True   # admin override of the approval rule
        self._req("POST", f"/repos/{full_name}/pulls/{number}/merge", json=body)

    def comment(self, full_name: str, number: int, body: str) -> None:
        self._req("POST", f"/repos/{full_name}/issues/{number}/comments", json={"body": body})

    def raw(self, full_name: str, path: str, ref: str) -> bytes:
        """A file's bytes at a ref, large-file storage resolved."""
        try:
            r = self.s.get(self._url(f"/repos/{full_name}/media/{quote(path)}"), params={"ref": ref}, timeout=300)
        except requests.RequestException as e:
            raise GiteaError(f"Can't reach {self.server}: {e}") from e
        if r.status_code == 404:
            raise GiteaError(f"{path} isn't in {full_name} at {ref[:10]}")
        if not r.ok:
            raise GiteaError(f"{r.status_code} reading {path}")
        return r.content

    def can_approve(self, full_name: str) -> bool:
        """With an approver team name set (Settings), members of that team in the repo's organisation;
        otherwise anyone who can merge (write access)."""
        team = (self.options.get("approver_team") or "").strip()
        owner = full_name.split("/")[0]
        if team:
            try:
                return any(t.get("name") == team and (t.get("organization") or {}).get("username") == owner
                           for t in self.my_teams())
            except ForgeError:
                return False
        try:
            perms = self._req("GET", f"/repos/{full_name}").get("permissions") or {}
        except ForgeError:
            return False
        return bool(perms.get("admin") or perms.get("push"))
