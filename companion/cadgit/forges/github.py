"""GitHub and GitHub Enterprise Server."""
from __future__ import annotations

import time
from urllib.parse import quote

import requests

from .base import APPROVALS, BROWSE_REMOTE, CREATE, FORKS, PULLS, Forge, ForgeError, Repo

LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"
_PARENT_LOOKUPS = 50   # most fork parents fetched per repos_visible() call


def _repo(d: dict) -> Repo:
    parent = d.get("parent") or None
    return Repo(
        full_name=d["full_name"], owner=d["owner"]["login"], name=d["name"],
        description=d.get("description") or "", fork=bool(d.get("fork")),
        parent=parent["full_name"] if parent else None,
        clone_url=d["clone_url"], html_url=d["html_url"], private=bool(d.get("private")),
        updated=d.get("updated_at") or "", owner_is_org=False, default_branch=d.get("default_branch") or "main",
    )


def _pull(d: dict) -> dict:
    head, base = d.get("head") or {}, d.get("base") or {}
    return {
        "number": d["number"], "title": d.get("title") or "", "body": d.get("body") or "",
        "state": "open" if d.get("state") == "open" else "closed",
        "html_url": d.get("html_url", ""), "created_at": d.get("created_at", ""), "updated_at": d.get("updated_at", ""),
        "mergeable": d.get("mergeable"), "merged": bool(d.get("merged") or d.get("merged_at")),
        "user": {"login": (d.get("user") or {}).get("login", "")},
        "head": {"ref": head.get("ref", ""), "sha": head.get("sha", ""),
                 "repo": {"full_name": (head.get("repo") or {}).get("full_name", "")}},
        "base": {"ref": base.get("ref", ""), "sha": base.get("sha", "")},
        "merge_base": base.get("sha", ""),
    }


_REVIEW_STATES = {"APPROVED": "APPROVED", "CHANGES_REQUESTED": "REQUEST_CHANGES", "COMMENTED": "COMMENT"}
_REVIEW_EVENTS = {"APPROVED": "APPROVE", "APPROVE": "APPROVE", "REQUEST_CHANGES": "REQUEST_CHANGES", "COMMENT": "COMMENT"}


class GitHub(Forge):
    kind = "github"
    label = "GitHub"
    features = frozenset({FORKS, PULLS, APPROVALS, CREATE, BROWSE_REMOTE})

    def __init__(self, server: str, token: str | None, **options):
        super().__init__(server or "https://github.com", token, **options)
        self.dotcom = self.server.split("://")[-1].lower() in ("github.com", "www.github.com")
        self.api = "https://api.github.com" if self.dotcom else f"{self.server}/api/v3"
        self.s = requests.Session()
        if token:
            self.s.headers["Authorization"] = f"Bearer {token}"
        self.s.headers["Accept"] = "application/vnd.github+json"
        self.s.headers["X-GitHub-Api-Version"] = "2022-11-28"
        self._parents: dict[str, str | None] = {}

    # --- plumbing ---
    def _send(self, method: str, url: str, path: str, **kw) -> requests.Response:
        try:
            r = self.s.request(method, url, timeout=kw.pop("timeout", 30), **kw)
        except requests.RequestException as e:
            raise ForgeError(f"Can't reach {self.server}: {e}") from e
        if r.status_code == 401:
            raise ForgeError("The server refused the access token. Sign in again.")
        if r.status_code >= 400:
            try:
                msg = r.json().get("message") or r.text
            except ValueError:
                msg = r.text
            raise ForgeError(f"{method} {path}: {r.status_code} {msg}".strip())
        return r

    def _req(self, method: str, path: str, **kw):
        r = self._send(method, f"{self.api}{path}", path, **kw)
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    def _paged(self, path: str, params: dict | None = None) -> list:
        out: list = []
        r = self._send("GET", f"{self.api}{path}", path, params=dict(params or {}, per_page=100))
        while True:
            out.extend(r.json() or [])
            nxt = r.links.get("next", {}).get("url")
            if not nxt:
                return out
            r = self._send("GET", nxt, path)

    # --- account ---
    def me(self) -> dict:
        d = self._req("GET", "/user")
        self.login = d.get("login", "")
        return {"login": self.login, "full_name": d.get("name") or "", "email": d.get("email") or None}

    def all_orgs(self) -> list[dict]:
        return [{"username": o["login"]} for o in self._paged("/user/orgs")]

    # --- repos ---
    def repos_visible(self) -> list[Repo]:
        data = self._paged("/user/repos", {"affiliation": "owner,collaborator,organization_member", "sort": "full_name"})
        lookups = 0
        for d in data:
            if not d.get("fork") or d.get("parent"):
                continue
            full = d["full_name"]
            if full not in self._parents and lookups < _PARENT_LOOKUPS:
                lookups += 1
                try:
                    self._parents[full] = ((self._req("GET", f"/repos/{full}") or {}).get("parent") or {}).get("full_name")
                except ForgeError:
                    self._parents[full] = None
            if self._parents.get(full):
                d["parent"] = {"full_name": self._parents[full]}
        return [_repo(d) for d in data]

    def repo(self, full_name: str) -> Repo:
        return _repo(self._req("GET", f"/repos/{full_name}"))

    def create_repo(self, name: str, description: str = "", org: str | None = None, private: bool = False) -> Repo:
        body = {"name": name, "description": description, "private": private, "auto_init": False}
        path = f"/orgs/{quote(org)}/repos" if org else "/user/repos"
        # GitHub has no default_branch on create; an empty repo takes the user's default (main) on first push.
        return _repo(self._req("POST", path, json=body))

    def fork(self, full_name: str, org: str | None = None, name: str | None = None) -> Repo:
        body: dict = {"default_branch_only": True}
        if org:
            body["organization"] = org
        if name:
            body["name"] = name
        d = self._req("POST", f"/repos/{full_name}/forks", json=body)
        new_full = d["full_name"]
        deadline = time.monotonic() + 20   # forks are created asynchronously
        while time.monotonic() < deadline:
            try:
                return self.repo(new_full)
            except ForgeError:
                time.sleep(1)
        return _repo(d)

    def blob(self, full_name: str, sha: str) -> bytes | None:
        import base64
        d = self._req("GET", f"/repos/{full_name}/git/blobs/{sha}")
        return base64.b64decode(((d or {}).get("content") or "").replace("\n", ""))

    def tree(self, full_name: str, ref: str = "main") -> list[dict]:
        try:
            d = self._req("GET", f"/repos/{full_name}/git/trees/{quote(ref, safe='')}", params={"recursive": "1"})
        except ForgeError as e:
            if "404" in str(e) or "409" in str(e):
                return []   # empty repo or missing ref
            raise
        return [{"path": t["path"], "size": t.get("size", 0), "type": "blob", "sha": t.get("sha", "")}
                for t in (d or {}).get("tree", []) if t["type"] == "blob"]

    def raw(self, full_name: str, path: str, ref: str) -> bytes:
        p = f"/repos/{full_name}/contents/{quote(path)}"
        try:
            r = self._send("GET", f"{self.api}{p}", p, params={"ref": ref},
                           headers={"Accept": "application/vnd.github.raw"}, timeout=300)
        except ForgeError as e:
            if " 404 " in str(e):
                raise ForgeError(f"{path} isn't in {full_name} at {ref[:10]}") from e
            raise
        data = r.content
        if not data.startswith(LFS_POINTER):
            return data
        return self._lfs_fetch(full_name, path, ref, data)

    def _lfs_fetch(self, full_name: str, path: str, ref: str, pointer: bytes) -> bytes:
        if self.dotcom:
            url = f"https://media.githubusercontent.com/media/{full_name}/{quote(ref, safe='')}/{quote(path)}"
            return self._send("GET", url, f"media {path}", timeout=300).content
        fields = dict(line.split(" ", 1) for line in pointer.decode("utf-8", "replace").splitlines() if " " in line)
        oid, size = fields.get("oid", "").removeprefix("sha256:"), int(fields.get("size", "0") or 0)
        try:
            r = requests.post(f"{self.lfs_url(full_name)}/objects/batch", auth=self.lfs_auth(), timeout=30,
                              headers={"Accept": "application/vnd.git-lfs+json", "Content-Type": "application/vnd.git-lfs+json"},
                              json={"operation": "download", "transfers": ["basic"], "objects": [{"oid": oid, "size": size}]})
            r.raise_for_status()
            obj = r.json()["objects"][0]
            if "error" in obj:
                raise ForgeError(f"Large file {path}: {obj['error'].get('message', 'not available')}")
            dl = obj["actions"]["download"]
            got = requests.get(dl["href"], headers=dl.get("header") or {}, timeout=300)
            got.raise_for_status()
            return got.content
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            raise ForgeError(f"Can't download large file {path}: {type(e).__name__}") from e

    def lfs_auth(self) -> tuple[str, str]:
        return (self.login or "x-access-token", self.token or "")

    # --- forks and change requests ---
    def create_pull(self, base_full: str, head_full: str, title: str, body: str = "", branch: str = "main") -> dict:
        head_owner = head_full.split("/")[0]
        payload = {"base": branch, "head": f"{head_owner}:{branch}", "title": title, "body": body}
        return _pull(self._req("POST", f"/repos/{base_full}/pulls", json=payload))

    def _perms(self, full_name: str) -> dict:
        return (self._req("GET", f"/repos/{full_name}") or {}).get("permissions") or {}

    def can_push(self, full_name: str, branch: str = "main") -> bool:
        try:
            b = self._req("GET", f"/repos/{full_name}/branches/{quote(branch, safe='')}") or {}
        except ForgeError as e:
            if ": 404 " not in f"{e} ":
                raise   # couldn't check: never guess that a direct push is fine
            return True   # no such branch yet (an empty repo): the first push makes it
        try:
            perms = self._perms(full_name)
        except ForgeError:
            perms = {}
        if not (perms.get("push") or perms.get("admin")):
            return False
        if not b.get("protected") or perms.get("admin"):
            return True
        prot = b.get("protection") or {}
        if "required_pull_request_reviews" in prot:
            return False
        try:   # the branch payload often omits review rules; ask directly (needs admin, so may 403/404)
            self._req("GET", f"/repos/{full_name}/branches/{quote(branch, safe='')}/protection/required_pull_request_reviews")
            return False
        except ForgeError as e:
            return " 404 " in str(e)   # 404: no review rule; 403: can't tell, assume reviews required

    def can_approve(self, full_name: str) -> bool:
        try:
            perms = self._perms(full_name)
        except ForgeError:
            return False
        return bool(perms.get("admin") or perms.get("maintain") or perms.get("push"))

    def pulls(self, full_name: str, state: str = "open") -> list[dict]:
        return [_pull(d) for d in self._paged(f"/repos/{full_name}/pulls", {"state": state})]

    def pull(self, full_name: str, number: int) -> dict:
        return _pull(self._req("GET", f"/repos/{full_name}/pulls/{number}"))

    def create_branch_pull(self, full_name: str, head_branch: str, title: str, body: str) -> dict:
        return _pull(self._req("POST", f"/repos/{full_name}/pulls",
                               json={"base": "main", "head": head_branch, "title": title, "body": body}))

    def edit_pull(self, full_name: str, number: int, **fields) -> dict:
        body = {k: v for k, v in fields.items() if k in ("body", "state", "title")}
        return _pull(self._req("PATCH", f"/repos/{full_name}/pulls/{number}", json=body))

    def pull_files(self, full_name: str, number: int) -> list[dict]:
        return [{"filename": f["filename"], "status": f.get("status", ""), "previous_filename": f.get("previous_filename")}
                for f in self._paged(f"/repos/{full_name}/pulls/{number}/files")]

    def pull_reviews(self, full_name: str, number: int) -> list[dict]:
        out = []
        for r in self._paged(f"/repos/{full_name}/pulls/{number}/reviews"):
            st = r.get("state", "")
            out.append({"state": _REVIEW_STATES.get(st, "COMMENT"), "body": r.get("body") or "",
                        "user": {"login": (r.get("user") or {}).get("login", "")},
                        "commit_id": r.get("commit_id", ""), "dismissed": st == "DISMISSED"})
        return out

    def review(self, full_name: str, number: int, event: str, body: str = "") -> dict:
        ev = _REVIEW_EVENTS.get(event.upper(), "COMMENT")
        return self._req("POST", f"/repos/{full_name}/pulls/{number}/reviews", json={"event": ev, "body": body})

    def merge(self, full_name: str, number: int, title: str, message: str = "", force: bool = False) -> None:
        # force: GitHub lets admins merge past required reviews when the rule allows admin bypass
        self._req("PUT", f"/repos/{full_name}/pulls/{number}/merge",
                  json={"merge_method": "merge", "commit_title": title, "commit_message": message})

    def comment(self, full_name: str, number: int, body: str) -> None:
        self._req("POST", f"/repos/{full_name}/issues/{number}/comments", json={"body": body})
