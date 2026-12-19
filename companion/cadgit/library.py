"""The CAD library: which repos exist, which are downloaded, their files, forks and locks, and the
actions on them. No UI here; the window and the bridge both call into this."""
from __future__ import annotations

import os

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import CAD_SUFFIXES, Settings, config_dir
from . import forges
from .forges import ForgeError, Repo

GiteaError = ForgeError
from .gitops import Git, GitError, Status


class LibraryError(Exception):
    pass


@dataclass
class RepoEntry:
    repo: Repo
    local: Path
    status: Status | None = None
    forks: list["RepoEntry"] = field(default_factory=list)
    locks: list[dict] = field(default_factory=list)

    @property
    def cloned(self) -> bool:
        return (self.local / ".git").exists()


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9._-]+", "-", name.strip().lower()).strip("-.")
    return s[:100] or "cad-project"


class Library:
    def __init__(self, settings: Settings, token: str | None):
        self.settings = settings
        self.token = token
        self.forge = forges.make(settings.kind, settings.server, token, **(settings.options or {}))
        self.me: dict = {}
        self.git = Git(token, "", "")
        self.orgs: list[str] = []
        self.entries: dict[str, RepoEntry] = {}   # full_name -> entry
        self.lock = threading.RLock()
        self.busy_paths: set[Path] = set()       # repos git is writing into right now

    # --- connection ---------------------------------------------------------------------------
    def connect(self) -> dict:
        self.me = self.forge.me()
        name = self.me.get("full_name") or self.me.get("login")
        email = self.me.get("email") or f"{self.me.get('login')}@noreply.cad"
        self.git = Git(self.token, name, email, self.forge.lfs_auth()[0])
        return self.me

    @property
    def login(self) -> str:
        return self.me.get("login", "")

    # --- layout on disk -----------------------------------------------------------------------
    def local_path(self, repo: Repo) -> Path:
        from urllib.parse import urlparse
        host = urlparse(repo.clone_url).hostname if "://" in repo.clone_url else repo.clone_url.split("@")[-1].split(":")[0]
        return self.settings.library_path / (host or "git") / repo.owner / repo.name

    def entry_for_path(self, path: str | Path) -> tuple[RepoEntry, str] | None:
        """The downloaded repo a file lies in, and the file's path inside it."""
        p = Path(path).resolve()
        with self.lock:
            for e in self.entries.values():
                try:
                    rel = p.relative_to(e.local.resolve())
                except ValueError:
                    continue
                if e.cloned:
                    return e, rel.as_posix()
        return None

    # --- refresh ------------------------------------------------------------------------------
    def refresh(self, with_status: bool = True) -> None:
        repos = self.forge.repos_visible()
        try:
            orgs = [o["username"] for o in self.forge.all_orgs()]
        except GiteaError:
            orgs = []
        org_set = {o.lower() for o in orgs}
        entries: dict[str, RepoEntry] = {}
        for r in repos:
            r.owner_is_org = r.owner.lower() in org_set
            old = self.entries.get(r.full_name)
            entries[r.full_name] = RepoEntry(r, self.local_path(r), old.status if old else None)
        for e in entries.values():
            if e.repo.parent and e.repo.parent in entries:
                entries[e.repo.parent].forks.append(e)
        if with_status:
            for e in entries.values():
                if e.cloned:
                    try:
                        e.status = self.git.status(e.local)
                    except GitError:
                        e.status = None
        with self.lock:
            self.orgs = sorted(orgs, key=str.lower)
            self.entries = entries

    def roots(self) -> list[RepoEntry]:
        """Repos that aren't forks of something visible: the main repos, each with its forks."""
        with self.lock:
            return sorted((e for e in self.entries.values() if not (e.repo.parent and e.repo.parent in self.entries)),
                          key=lambda e: (e.repo.owner.lower(), e.repo.name.lower()))

    def files(self, e: RepoEntry) -> list[dict]:
        """Files of a repo: from disk when downloaded (with local changes), else from the server."""
        if e.cloned:
            modified = set((e.status.modified if e.status else []))
            out = []
            for f in sorted(e.local.rglob("*")):
                if not f.is_file() or ".git" in f.relative_to(e.local).parts:
                    continue
                rel = f.relative_to(e.local).as_posix()
                if rel in (".gitattributes",):
                    continue
                out.append({"path": rel, "size": f.stat().st_size, "local": str(f),
                            "modified": any(m.strip('"').endswith(rel) for m in modified)})
            return out
        return [{"path": t["path"], "size": t["size"], "local": None, "modified": False}
                for t in self.forge.tree(e.repo.full_name) if t["path"] != ".gitattributes"]

    def load_locks(self, e: RepoEntry) -> list[dict]:
        e.locks = self.forge.locks(e.repo.full_name)
        return e.locks

    # --- actions ------------------------------------------------------------------------------
    def _guard(self, e: RepoEntry):
        lib = self

        class _G:
            def __enter__(self_):
                lib.busy_paths.add(e.local)

            def __exit__(self_, *a):
                # keep it marked a moment so the file watcher ignores git's own writes
                threading.Timer(3.0, lambda: lib.busy_paths.discard(e.local)).start()
        return _G()

    def ensure_cloned(self, e: RepoEntry) -> None:
        if e.cloned:
            return
        with self._guard(e):
            self.git.clone(e.repo.clone_url, e.local)
            if e.repo.fork and e.repo.parent and e.repo.parent in self.entries:
                self.git.add_upstream(e.local, self.entries[e.repo.parent].repo.clone_url)
        e.status = self.git.status(e.local)

    def pull(self, e: RepoEntry) -> str:
        if not e.cloned:
            self.ensure_cloned(e)
            return "Downloaded."
        with self._guard(e):
            out = self.git.pull(e.local)
        e.status = self.git.status(e.local)
        return out.strip() or "Up to date."

    # --- saving: straight to main, or to a work branch that waits for approval ---------------
    def work_branch(self) -> str:
        return f"work/{self.login}"

    def needs_approval(self, e: RepoEntry) -> bool:
        """True when main is protected for this user: saves go to their work branch and a change request."""
        if e.repo.owner == self.login or not self.forge.has(forges.PULLS):
            return False
        if (self.settings.options or {}).get("approvals") == "off":
            return False
        return not self.forge.can_push(e.repo.full_name, "main")

    def commit(self, e: RepoEntry, message: str, paths: list[Path] | None = None) -> str | bool:
        """Commit and push. Returns False (nothing to commit), "pushed" (main updated) or "proposed"
        (on the work branch, in a change request waiting for approval)."""
        message = message.strip()
        if not message:
            raise LibraryError("Say what changed before committing.")
        approval = self.needs_approval(e)
        branch = self.work_branch() if approval else "main"
        with self._guard(e):
            done = self.git.commit_and_push(e.local, message, paths, branch=branch)
        e.status = self.git.status(e.local)
        if not approval:
            return "pushed" if done else False
        rels = [str(p.relative_to(e.local)) for p in (paths or [])]
        pr = self.forge.open_pull_from(e.repo.full_name, branch)
        if not done:
            # nothing new to commit, but unapproved work on the branch with no open request (e.g. withdrawn):
            # offer it again
            if pr or not self.git.run(e.local, "rev-list", "--count", "origin/main..HEAD", check=False).strip() not in ("", "0"):
                return False
            with self._guard(e):
                self.git.push(e.local)
        line = f"- {message}" + (f"  ({', '.join(rels)})" if rels else "")
        if pr:
            self.forge.edit_pull(e.repo.full_name, pr["number"], body=(pr.get("body") or "").rstrip() + "\n" + line)
        else:
            pr = self.forge.create_branch_pull(e.repo.full_name, branch, message,
                                               f"Changes from {self.login}, waiting for approval:\n\n{line}")
        self._remember_locks(e, pr["number"], rels)
        return "proposed"

    # locks stay on until the change is approved or sent back; then the owner's app releases them
    def _pending_file(self) -> Path:
        return config_dir() / "pending-unlocks.json"

    def _pending(self) -> dict:
        try:
            return json.loads(self._pending_file().read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def _remember_locks(self, e: RepoEntry, number: int, rels: list[str]) -> None:
        d = self._pending()
        key = f"{e.repo.full_name}#{number}"
        d[key] = sorted(set(d.get(key, [])) | set(rels))
        self._pending_file().write_text(json.dumps(d, indent=1), "utf-8")

    def release_finished_locks(self) -> list[str]:
        """Unlock my files whose change request has been approved or sent back. Returns what it released."""
        d = self._pending()
        released, keep = [], {}
        for key, rels in d.items():
            full, _, num = key.partition("#")
            try:
                pr = self.forge.pull(full, int(num))
            except (GiteaError, ValueError):
                keep[key] = rels
                continue
            if pr.get("state") == "open":
                keep[key] = rels
                continue
            e = self.entries.get(full)
            mine = {l["path"] for l in self.forge.locks(full) if l["owner"] == self.login}
            for rel in rels:
                if e and e.cloned and rel in mine:
                    try:
                        self.git.unlock(e.local, rel)
                        released.append(f"{full}/{rel}")
                    except GitError:
                        pass
        self._pending_file().write_text(json.dumps(keep, indent=1), "utf-8")
        return released

    def _safe_reviews(self, full: str, n: int) -> list[dict]:
        try:
            return self.forge.pull_reviews(full, n)
        except GiteaError:
            return []

    # --- thumbnails ---------------------------------------------------------------------------
    def thumbnail(self, e: RepoEntry, cli_override: str = "") -> Path | None:
        """A small picture of the repo's main design (main branch on the server), or None."""
        from . import preview
        if not self.forge.has(forges.BROWSE_REMOTE):
            # no web API (plain git): use the downloaded copy, keyed by its git blob id
            if not e.cloned:
                return None
            files = self.git.run(e.local, "ls-files", "-s", check=False).splitlines()
            blobs = {l.split("\t", 1)[1]: l.split()[1] for l in files if "\t" in l}
            rel = preview.pick_thumbnail_file(list(blobs))
            if not rel or preview._is_lfs_pointer(e.local / rel):
                return None
            return preview.thumbnail(e.local / rel, blobs[rel], cli_override)
        tree = self.forge.tree(e.repo.full_name, e.repo.default_branch or "main")
        rel = preview.pick_thumbnail_file([f["path"] for f in tree])
        if not rel:
            return None
        sha = next(f["sha"] for f in tree if f["path"] == rel)
        out = preview.thumb_path(sha)
        if out.exists():
            return out
        local = e.local / rel
        src = local if e.cloned and local.exists() and not preview._is_lfs_pointer(local) \
            else self.version_file(e.repo.full_name, rel, "main")
        return preview.thumbnail(src, sha, cli_override)

    # --- approvals ----------------------------------------------------------------------------
    def _can_approve(self, full: str) -> bool:
        cache = self.__dict__.setdefault("_approve_cache", {})
        if full not in cache:
            try:
                cache[full] = self.forge.can_approve(full)
            except ForgeError:
                cache[full] = False
        return cache[full]

    def change_requests(self) -> list[dict]:
        """Open change requests in every repo I can see (not forks): waiting ones I can approve, and mine."""
        self.__dict__["_approve_cache"] = {}
        out = []
        if not self.forge.has(forges.PULLS):
            return out
        for e in list(self.entries.values()):
            if e.repo.fork:
                continue
            try:
                pulls = self.forge.pulls(e.repo.full_name, "open")
            except GiteaError:
                continue
            for p in pulls:
                author = (p.get("user") or {}).get("login", "")
                reviews = self._safe_reviews(e.repo.full_name, p["number"])
                head = (p.get("head") or {}).get("sha", "")
                # a send-back counts until the author saves again (a new head commit)
                sent_back = [r for r in reviews if r.get("state") == "REQUEST_CHANGES" and not r.get("dismissed")
                             and r.get("commit_id") == head]
                approved = [r for r in reviews if r.get("state") == "APPROVED" and not r.get("dismissed")]
                out.append({
                    "repo": e.repo.full_name, "number": p["number"], "title": p.get("title", ""),
                    "body": p.get("body") or "", "author": author, "url": p.get("html_url", ""),
                    "created": (p.get("created_at") or "")[:10], "updated": (p.get("updated_at") or "")[:16].replace("T", " "),
                    "head_repo": ((p.get("head") or {}).get("repo") or {}).get("full_name", e.repo.full_name),
                    "head_sha": (p.get("head") or {}).get("sha", ""),
                    "base": p.get("merge_base") or (p.get("base") or {}).get("sha") or "main",
                    "mergeable": p.get("mergeable", True),
                    "mine": author == self.login,
                    "can_approve": author != self.login and self._can_approve(e.repo.full_name),
                    "status": ("sent back" if sent_back else "approved" if approved else "waiting for approval"),
                    "notes": "\n".join(f"{r.get('user', {}).get('login', '')}: {r.get('body', '')}"
                                        for r in sent_back if r.get("body")),
                })
        out.sort(key=lambda c: c["updated"], reverse=True)
        return out

    def change_files(self, c: dict) -> list[dict]:
        return [{"path": f["filename"], "status": f.get("status", ""), "old": f.get("previous_filename") or f["filename"]}
                for f in self.forge.pull_files(c["repo"], c["number"])]

    def version_file(self, full: str, path: str, ref: str) -> Path:
        """A file at a ref, downloaded into the preview cache (named by ref so it's fetched once)."""
        from .preview import cache_dir
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{full}_{ref[:16]}_{path}")
        out = cache_dir() / "versions" / safe
        out.parent.mkdir(parents=True, exist_ok=True)
        if not out.exists():
            tmp = out.with_name(out.name + ".part")
            tmp.write_bytes(self.forge.raw(full, path, ref))
            tmp.replace(out)
        return out

    def approve(self, c: dict, note: str = "") -> str:
        if not c.get("can_approve"):
            raise LibraryError("Only people allowed to approve in this project can approve, and not their own changes.")
        self.forge.review(c["repo"], c["number"], "APPROVED", note or "Approved")
        self.forge.merge(c["repo"], c["number"], c["title"], note)
        return f"{c['repo']}: approved, main updated."

    def send_back(self, c: dict, note: str) -> str:
        if not note.strip():
            raise LibraryError("Say why it's going back, so the author knows what to change.")
        self.forge.review(c["repo"], c["number"], "REQUEST_CHANGES", note.strip())
        return f"{c['repo']}: sent back to {c['author']}."

    def withdraw(self, c: dict) -> str:
        self.forge.edit_pull(c["repo"], c["number"], state="closed")
        return f"{c['repo']}: change request withdrawn."

    def lock_file(self, e: RepoEntry, rel: str) -> str:
        self.ensure_cloned(e)
        try:
            return self.git.lock(e.local, rel)
        except GitError as err:
            if "already created lock" in str(err) or "already locked" in str(err).lower():
                owner = next((l["owner"] for l in self.forge.locks(e.repo.full_name) if l["path"] == rel), "")
                if owner == self.login:
                    return f"{rel} is already locked by you."
                raise LibraryError(f"{rel} is locked by {owner or 'someone else'}.") from err
            raise

    # --- removing a local copy ------------------------------------------------------------
    def removal_risks(self, e: RepoEntry) -> dict:
        """What would be lost by deleting this local copy: changed files, unsent commits, my locks."""
        st = self.git.status(e.local)
        try:
            mine = [l["path"] for l in self.forge.locks(e.repo.full_name) if l.get("owner") == self.login]
        except Exception:
            mine = []
        return {"modified": list(st.modified), "ahead": st.ahead,
                "branch": st.branch, "locks": mine}

    def remove_local(self, e: RepoEntry, release_locks: bool = True) -> str:
        """Delete the downloaded folder. The project stays on the server."""
        import shutil
        import stat
        released = 0
        if release_locks:
            for rel in self.removal_risks(e)["locks"]:
                try:
                    self.git.unlock(e.local, rel, False)
                    released += 1
                except Exception:
                    pass

        def writable(fn, path, _exc):
            # lockable CAD files are read-only until locked; Windows refuses to delete them otherwise
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            fn(path)
        with self._guard(e):
            shutil.rmtree(e.local, onerror=writable)
        e.status = None
        return f"Removed {e.local}" + (f"; released {released} lock(s)" if released else "")

    def unlock_file(self, e: RepoEntry, rel: str, force: bool = False) -> str:
        self.ensure_cloned(e)
        return self.git.unlock(e.local, rel, force)

    def create_repo(self, name: str, description: str, owner: str | None) -> RepoEntry:
        org = owner if owner and owner != self.login else None
        r = self.forge.create_repo(slug(name), description or name, org=org)
        e = RepoEntry(r, self.local_path(r))
        with self._guard(e):
            self.git.init_new(r.clone_url, e.local, name)
        e.status = self.git.status(e.local)
        with self.lock:
            self.entries[r.full_name] = e
        return e

    def fork(self, e: RepoEntry, into_org: str | None = None) -> RepoEntry:
        r = self.forge.fork(e.repo.full_name, org=into_org)
        f = RepoEntry(r, self.local_path(r))
        for _ in range(10):   # the fork's git data appears a moment after the API answers
            try:
                with self._guard(f):
                    self.git.clone(r.clone_url, f.local)
                break
            except GitError:
                time.sleep(1.5)
        self.git.add_upstream(f.local, e.repo.clone_url)
        f.status = self.git.status(f.local)
        with self.lock:
            self.entries[r.full_name] = f
            e.forks.append(f)
        return f

    def update_from_parent(self, e: RepoEntry) -> str:
        if not e.repo.fork or not e.repo.parent:
            raise LibraryError("This repo isn't a fork.")
        self.ensure_cloned(e)
        parent = self.entries.get(e.repo.parent)
        if parent:
            self.git.add_upstream(e.local, parent.repo.clone_url)
        with self._guard(e):
            out = self.git.merge_upstream(e.local)
            self.git.push(e.local)
        e.status = self.git.status(e.local)
        return out.strip() or "Up to date with the original."

    def pull_request(self, e: RepoEntry, title: str, body: str) -> str:
        if not e.repo.parent:
            raise LibraryError("Only a fork can ask its original repo to take its changes.")
        pr = self.forge.create_pull(e.repo.parent, e.repo.full_name, title, body)
        return pr.get("html_url", "")

    def history(self, e: RepoEntry, rel: str | None = None) -> list[dict]:
        if not e.cloned:
            return []
        return self.git.log(e.local, rel)

    # --- the bridge state the SolidCraft plugin reads -----------------------------------------
    def bridge_state(self, connected: bool, solidcraft: bool) -> dict:
        rows = []
        with self.lock:
            for root in self.roots():
                family = [root] + sorted(root.forks, key=lambda f: (f.repo.owner != self.login, f.repo.owner.lower()))
                for e in family:
                    kind = "main" if e is root else ("my fork" if e.repo.owner == self.login else f"fork by {e.repo.owner}")
                    base = {"repo": e.repo.full_name, "kind": kind, "parent": e.repo.parent or "",
                            "status": e.status.label if e.status else ("not downloaded" if not e.cloned else "")}
                    if e.cloned:
                        for f in self.files(e):
                            if Path(f["path"]).suffix.lower() in CAD_SUFFIXES:
                                rows.append(dict(base, file=f["path"], local=f["local"],
                                                 state="changed" if f["modified"] else base["status"]))
                    else:
                        rows.append(dict(base, file="", local="", state="not downloaded"))
        return {"version": 1, "updated": int(time.time()), "server": self.settings.server, "user": self.login,
                "connected": connected, "solidcraft": solidcraft, "library": str(self.settings.library_path),
                "orgs": self.orgs, "rows": rows}

    def write_bridge(self, connected: bool, solidcraft: bool) -> None:
        b = self.settings.bridge_path
        (b / "requests").mkdir(parents=True, exist_ok=True)
        tmp = b / "state.json.tmp"
        tmp.write_text(json.dumps(self.bridge_state(connected, solidcraft), indent=1), "utf-8")
        tmp.replace(b / "state.json")
