"""GitLab (gitlab.com and self-managed). Projects are named by their full namespace path."""
from __future__ import annotations

import re
import time
from urllib.parse import quote

import requests

from .base import APPROVALS, BROWSE_REMOTE, CREATE, FORKS, PULLS, Forge, ForgeError, Repo


CHANGES_MARK = re.compile(r"\[changes requested @([0-9a-f]*)\]")
DEVELOPER, MAINTAINER = 30, 40


def _pid(full: str) -> str:
    return quote(full, safe="")


def _repo(d: dict) -> Repo:
    ns = d.get("namespace") or {}
    parent = d.get("forked_from_project") or None
    return Repo(
        full_name=d["path_with_namespace"], owner=ns.get("full_path") or d["path_with_namespace"].rsplit("/", 1)[0],
        name=d["path"], description=d.get("description") or "", fork="forked_from_project" in d,
        parent=parent["path_with_namespace"] if parent else None,
        clone_url=d.get("http_url_to_repo") or "", html_url=d.get("web_url") or "",
        private=d.get("visibility") != "public", updated=d.get("last_activity_at") or "",
        owner_is_org=ns.get("kind") == "group", default_branch=d.get("default_branch") or "main",
    )


class GitLab(Forge):
    kind = "gitlab"
    label = "GitLab"
    features = frozenset({FORKS, PULLS, APPROVALS, CREATE, BROWSE_REMOTE})

    def __init__(self, server: str, token: str | None, **options):
        super().__init__(server or "https://gitlab.com", token, **options)
        self.s = requests.Session()
        if token:
            self.s.headers["PRIVATE-TOKEN"] = token
        self.s.headers["Accept"] = "application/json"
        self._paths: dict[int, str] = {}   # project id -> path_with_namespace
        self._user_id: int | None = None

    # --- plumbing ---
    def _url(self, path: str) -> str:
        return f"{self.server}/api/v4{path}"

    def _send(self, method: str, path: str, **kw) -> requests.Response:
        try:
            r = self.s.request(method, self._url(path), timeout=kw.pop("timeout", 30), **kw)
        except requests.RequestException as e:
            raise ForgeError(f"Can't reach {self.server}: {type(e).__name__}") from e
        if r.status_code == 401:
            raise ForgeError("The server refused the access token. Sign in again.")
        if r.status_code >= 400:
            try:
                j = r.json()
                msg = j.get("message") or j.get("error") or r.text
            except ValueError:
                msg = r.text
            raise ForgeError(f"{method} {path.split('?')[0]}: {r.status_code} {msg}".strip())
        return r

    def _req(self, method: str, path: str, **kw):
        r = self._send(method, path, **kw)
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    def _paged(self, path: str, params: dict | None = None) -> list:
        out, page = [], "1"
        while page:
            r = self._send("GET", path, params=dict(params or {}, page=page, per_page=100))
            batch = r.json() if r.content else []
            out.extend(batch or [])
            page = r.headers.get("X-Next-Page", "")
        return out

    def _project(self, full: str) -> dict:
        d = self._req("GET", f"/projects/{_pid(full)}")
        self._paths[d["id"]] = d["path_with_namespace"]
        return d

    def _path_of(self, project_id: int | None) -> str:
        if not project_id:
            return ""
        if project_id not in self._paths:
            try:
                self._paths[project_id] = self._req("GET", f"/projects/{project_id}")["path_with_namespace"]
            except ForgeError:
                return ""
        return self._paths[project_id]

    def _access(self, full: str) -> int:
        perms = self._project(full).get("permissions") or {}
        levels = [(perms.get(k) or {}).get("access_level") or 0 for k in ("project_access", "group_access")]
        return max(levels)

    # --- account ---
    def me(self) -> dict:
        d = self._req("GET", "/user")
        self.login = d.get("username", "")
        self._user_id = d.get("id")
        return {"login": self.login, "full_name": d.get("name", ""), "email": d.get("public_email") or d.get("email") or ""}

    def all_orgs(self) -> list[dict]:
        return [{"username": g["full_path"]} for g in self._paged("/groups", {"min_access_level": 10})]

    # --- repos ---
    def repos_visible(self) -> list[Repo]:
        data = self._paged("/projects", {"membership": "true", "simple": "false", "order_by": "path", "sort": "asc"})
        return [_repo(d) for d in data]

    def repo(self, full_name: str) -> Repo:
        return _repo(self._project(full_name))

    def _namespace_id(self, path: str) -> int:
        try:
            return self._req("GET", f"/namespaces/{_pid(path)}")["id"]
        except ForgeError:
            for ns in self._req("GET", "/namespaces", params={"search": path}) or []:
                if ns.get("full_path") == path:
                    return ns["id"]
            return self._req("GET", f"/groups/{_pid(path)}")["id"]

    def create_repo(self, name: str, description: str = "", org: str | None = None, private: bool = False) -> Repo:
        body: dict = {"name": name, "path": name, "description": description, "initialize_with_readme": False,
                      "default_branch": "main", "visibility": "private" if private else "public"}
        if org:
            body["namespace_id"] = self._namespace_id(org)
        return _repo(self._req("POST", "/projects", json=body))

    def fork(self, full_name: str, org: str | None = None, name: str | None = None) -> Repo:
        body: dict = {}
        if org:
            body["namespace_path"] = org
        if name:
            body["name"] = body["path"] = name
        d = self._req("POST", f"/projects/{_pid(full_name)}/fork", json=body)
        for _ in range(30):   # forking copies the repository in the background
            if d.get("import_status") in (None, "none", "finished"):
                break
            if d.get("import_status") == "failed":
                raise ForgeError(f"GitLab couldn't fork {full_name}.")
            time.sleep(1)
            d = self._req("GET", f"/projects/{d['id']}")
        return _repo(d)

    def blob(self, full_name: str, sha: str) -> bytes | None:
        r = self._send("GET", f"/projects/{_pid(full_name)}/repository/blobs/{sha}/raw")
        return r.content

    def tree(self, full_name: str, ref: str = "main") -> list[dict]:
        try:
            items = self._paged(f"/projects/{_pid(full_name)}/repository/tree", {"recursive": "true", "ref": ref})
        except ForgeError as e:
            if " 404 " in str(e):
                return []   # empty project or no such branch
            raise
        return [{"path": t["path"], "size": 0, "type": "blob", "sha": t.get("id", "")} for t in items if t["type"] == "blob"]

    def raw(self, full_name: str, path: str, ref: str) -> bytes:
        try:
            r = self._send("GET", f"/projects/{_pid(full_name)}/repository/files/{quote(path, safe='')}/raw",
                           params={"ref": ref, "lfs": "true"}, timeout=300)
        except ForgeError as e:
            if " 404 " in str(e):
                raise ForgeError(f"{path} isn't in {full_name} at {ref[:10]}") from e
            raise
        return r.content

    # --- merge requests ---
    def _mr(self, d: dict) -> dict:
        refs = d.get("diff_refs") or {}
        return {
            "number": d["iid"], "title": d.get("title", ""), "body": d.get("description") or "",
            "state": "open" if d.get("state") == "opened" else "closed", "merged": d.get("state") == "merged",
            "html_url": d.get("web_url", ""), "created_at": d.get("created_at", ""), "updated_at": d.get("updated_at", ""),
            "mergeable": d.get("merge_status") == "can_be_merged",
            "user": {"login": (d.get("author") or {}).get("username", "")},
            "head": {"ref": d.get("source_branch", ""), "sha": d.get("sha") or "",
                     "repo": {"full_name": self._path_of(d.get("source_project_id"))}},
            "base": {"ref": d.get("target_branch", ""), "sha": refs.get("base_sha") or ""},
            "merge_base": refs.get("base_sha") or "",
        }

    def _mrs(self, full: str) -> str:
        return f"/projects/{_pid(full)}/merge_requests"

    def create_pull(self, base_full: str, head_full: str, title: str, body: str = "", branch: str = "main") -> dict:
        target = self._project(base_full)["id"]
        d = self._req("POST", self._mrs(head_full), json={"source_branch": branch, "target_branch": branch,
                                                          "target_project_id": target, "title": title, "description": body})
        return self._mr(d)

    def can_push(self, full_name: str, branch: str = "main") -> bool:
        try:
            level = self._access(full_name)
            prot = self._req("GET", f"/projects/{_pid(full_name)}/protected_branches/{quote(branch, safe='')}")
        except ForgeError as e:
            if ": 404 " not in f"{e} ":
                raise   # couldn't check: never guess that a direct push is fine
            return True   # unprotected or missing branch
        if level < DEVELOPER:
            return False
        allowed = [a.get("access_level") for a in prot.get("push_access_levels") or []]
        if self._user_id and any(a.get("user_id") == self._user_id for a in prot.get("push_access_levels") or []):
            return True
        return any(a is not None and 0 < a <= level for a in allowed)

    def can_approve(self, full_name: str) -> bool:
        try:
            return self._access(full_name) >= MAINTAINER
        except ForgeError:
            return False

    def pulls(self, full_name: str, state: str = "open") -> list[dict]:
        st = {"open": "opened", "closed": "closed", "all": "all"}.get(state, state)
        return [self._mr(d) for d in self._paged(self._mrs(full_name), {"state": st})]

    def pull(self, full_name: str, number: int) -> dict:
        return self._mr(self._req("GET", f"{self._mrs(full_name)}/{number}"))

    def create_branch_pull(self, full_name: str, head_branch: str, title: str, body: str) -> dict:
        d = self._req("POST", self._mrs(full_name), json={"source_branch": head_branch, "target_branch": "main",
                                                          "title": title, "description": body})
        return self._mr(d)

    def edit_pull(self, full_name: str, number: int, **fields) -> dict:
        body: dict = {}
        if "body" in fields:
            body["description"] = fields["body"]
        if "title" in fields:
            body["title"] = fields["title"]
        if fields.get("state") == "closed":
            body["state_event"] = "close"
        elif fields.get("state") == "open":
            body["state_event"] = "reopen"
        return self._mr(self._req("PUT", f"{self._mrs(full_name)}/{number}", json=body))

    def pull_files(self, full_name: str, number: int) -> list[dict]:
        try:
            diffs = self._paged(f"{self._mrs(full_name)}/{number}/diffs")
        except ForgeError:   # GitLab older than 15.7
            diffs = (self._req("GET", f"{self._mrs(full_name)}/{number}/changes") or {}).get("changes", [])
        out = []
        for c in diffs:
            status = ("added" if c.get("new_file") else "deleted" if c.get("deleted_file")
                      else "renamed" if c.get("renamed_file") else "modified")
            out.append({"filename": c.get("new_path", ""), "status": status, "previous_filename": c.get("old_path", "")})
        return out

    def pull_reviews(self, full_name: str, number: int) -> list[dict]:
        out: list[dict] = []
        try:
            appr = self._req("GET", f"{self._mrs(full_name)}/{number}/approvals") or {}
            for a in appr.get("approved_by") or []:
                out.append({"state": "APPROVED", "body": "", "user": {"login": (a.get("user") or {}).get("username", "")},
                            "commit_id": "", "dismissed": False})
        except ForgeError:
            pass
        for n in self._paged(f"{self._mrs(full_name)}/{number}/notes", {"sort": "asc"}):
            body = n.get("body") or ""
            m = CHANGES_MARK.search(body)
            if n.get("system") or not m or n.get("resolved"):
                continue
            out.append({"state": "REQUEST_CHANGES", "body": CHANGES_MARK.sub("", body).strip(),
                        "user": {"login": (n.get("author") or {}).get("username", "")}, "commit_id": m.group(1),
                        "dismissed": False})
        return out

    def review(self, full_name: str, number: int, event: str, body: str = "") -> dict:
        if event == "APPROVED":
            try:
                self._req("POST", f"{self._mrs(full_name)}/{number}/approve")
            except ForgeError as e:
                if " 403 " not in str(e) and " 404 " not in str(e):
                    raise
                body = ("Approved. " + body).strip()   # approvals unavailable on this tier: leave a note instead
            if body:
                self.comment(full_name, number, body)
            return {"state": "APPROVED", "body": body}
        if event == "REQUEST_CHANGES":
            sha = self.pull(full_name, number)["head"]["sha"]
            self.comment(full_name, number, f"{body}\n\n[changes requested @{sha}]".strip())
            return {"state": "REQUEST_CHANGES", "body": body, "commit_id": sha}
        self.comment(full_name, number, body)
        return {"state": "COMMENT", "body": body}

    def merge(self, full_name: str, number: int, title: str, message: str = "", force: bool = False) -> None:
        # force: GitLab merges your own MR when the project's approval rules allow it
        msg = f"{title}\n\n{message}".strip() if message else title
        self._req("PUT", f"{self._mrs(full_name)}/{number}/merge", json={"merge_commit_message": msg})

    def comment(self, full_name: str, number: int, body: str) -> None:
        self._req("POST", f"{self._mrs(full_name)}/{number}/notes", json={"body": body})

    # --- large files ---
    def lfs_auth(self) -> tuple[str, str]:
        return (self.login or "oauth2", self.token or "")

    def lfs_url(self, full_name: str) -> str:
        return f"{self.server}/{full_name}.git/info/lfs"
