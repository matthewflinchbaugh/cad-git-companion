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

from .config import _LFS_LOCKABLE, CAD_SUFFIXES, REFERENCE_DIR, Settings, config_dir, is_native, is_reference
from . import forges
from .forges import ForgeError, Repo

ForgeError = ForgeError
from .gitops import TOP_FILES, Git, GitError, Status
from . import references as refs_mod


class SaveBlocked(Exception):
    """A save that would overwrite someone else's newer work, or touch a file someone else has locked."""

    def __init__(self, stale: list[dict], locked: list[dict]):
        self.stale, self.locked = stale, locked
        lines = [f"{s['path']}: a newer version was saved by {s['who'] or 'someone'} on {s['when']}" for s in stale]
        lines += [f"{l['path']}: locked by {l['owner']}" for l in locked]
        super().__init__("Not saved, to protect other people's work:\n" + "\n".join(lines))


class LibraryError(Exception):
    pass


@dataclass
class RepoEntry:
    repo: Repo
    local: Path
    status: Status | None = None
    forks: list["RepoEntry"] = field(default_factory=list)
    locks: list[dict] = field(default_factory=list)
    new: bool = False   # a folder someone made by hand: not a repo on the server yet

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
        self.fresh: list[RepoEntry] = []         # folders that aren't on the server yet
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
        except ForgeError:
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
        self.new_folders()

    # --- folders made by hand -------------------------------------------------------------------
    def _owner_dir(self, owner: str) -> Path:
        with self.lock:
            some = next(iter(self.entries.values()), None)
        url = some.repo.clone_url if some else (self.forge.server or "") + "/x/y.git"
        return self.local_path(Repo(f"{owner}/x", owner, "x", "", False, None, url, "", False, "", False)).parent

    def new_folders(self) -> list[RepoEntry]:
        """Folders with CAD files in them that someone made inside a group folder and that aren't repos yet."""
        if not self.forge.has(forges.CREATE):
            return []
        with self.lock:
            owners = [o for o in dict.fromkeys(self.orgs + [self.login]) if o]
            busy = {str(p).lower() for p in self.busy_paths}
        homes = {o: self._owner_dir(o) for o in owners}
        taken = {str(h).lower() for h in homes.values()}
        out = []
        for owner, home in homes.items():
            try:
                kids = sorted(home.iterdir())
            except OSError:
                continue
            for k in kids:
                low = str(k).lower()
                if (k.name.startswith((".", "_")) or k.is_symlink() or not k.is_dir() or low in busy
                        or any(t == low or t.startswith(low + os.sep) for t in taken) or not self._has_cad(k)):
                    continue
                r = Repo(f"{owner}/{k.name}", owner, k.name, "", False, None, "", "", False, "", owner != self.login)
                out.append(RepoEntry(r, k, new=True))
        with self.lock:
            self.fresh = out
        return out

    @staticmethod
    def _has_cad(folder: Path) -> bool:
        """At least one CAD file, and no git repo anywhere inside (those are someone's own business)."""
        found = False
        for _, dirs, files in os.walk(folder):
            if ".git" in dirs or ".git" in files:
                return False
            found = found or any(Path(f).suffix.lower() in CAD_SUFFIXES and not f.startswith((".", "~")) for f in files)
        return found

    def _server_empty(self, full_name: str) -> bool:
        """True for a repo without a single file (left by an earlier try that couldn't upload)."""
        try:
            return not self.forge.tree(full_name, "main")
        except ForgeError as err:
            return ": 404 " in f"{err} " or ": 409 " in f"{err} "

    def add_folder(self, e: RepoEntry, name: str, description: str = "") -> RepoEntry:
        """Turn a folder made by hand into a repo: create it on the server and upload what's in the folder."""
        if not e.local.is_dir():
            raise LibraryError(f"{e.local} isn't there any more.")
        owner, want = e.repo.owner, slug(name)
        with self.lock:
            clash = next((x for x in self.entries.values() if x.repo.full_name.lower() == f"{owner}/{want}".lower()), None)
        if clash and not self._server_empty(clash.repo.full_name):
            raise LibraryError(f"{clash.repo.full_name} already exists on the server. Give the new project another name, "
                               "or download that project and put the files in it.")
        old, dst = e.local, e.local.with_name(want)
        if dst.exists() and not dst.samefile(old):
            raise LibraryError(f"There is already a folder called {want} next to this one. Choose another name.")
        with self._guard(RepoEntry(e.repo, old)), self._guard(RepoEntry(e.repo, dst)):
            try:
                if old.name != want:
                    old.rename(dst)   # the folder carries the repo's name, like every other project
            except OSError as err:
                raise LibraryError(f"Can't rename the folder to {want}: {err.strerror}. Close any file open from it and "
                                   "try again.")
            try:
                r = clash.repo if clash else self.forge.create_repo(want, description or name,
                                                               org=owner if owner != self.login else None)
            except ForgeError:
                if old.name != want:
                    dst.rename(old)
                raise
            made = RepoEntry(r, self.local_path(r))
            try:
                self.git.init_new(r.clone_url, dst, name)
            except GitError as err:
                import shutil
                shutil.rmtree(dst / ".git", ignore_errors=True)   # made a moment ago, holds nothing else
                with self.lock:
                    self.entries[r.full_name] = made   # so another try reuses the empty repo
                raise LibraryError(f"The project was created, but its files couldn't be uploaded. They're all still in "
                                   f"{dst}; try adding it again.\n\n{err}")
        made.status = self.git.status(made.local)
        with self.lock:
            self.entries[r.full_name] = made
            self.fresh = [x for x in self.fresh if x is not e]
        return made

    def roots(self, new: bool = False) -> list[RepoEntry]:
        """Repos that aren't forks of something visible: the main repos, each with its forks.
        With `new`, also the folders that aren't on the server yet."""
        with self.lock:
            fresh = list(self.fresh) if new else []
            return sorted(fresh + [e for e in self.entries.values()
                                   if not (e.repo.parent and e.repo.parent in self.entries)],
                          key=lambda e: (e.repo.owner.lower(), e.repo.name.lower()))

    def files(self, e: RepoEntry) -> list[dict]:
        """Every file of a repo: what's on disk (with local changes) plus, when only some folders are
        downloaded or nothing is, what's still only on the server."""
        out: dict[str, dict] = {}
        sparse = e.cloned and self.folders(e) is not None
        if e.cloned or e.new:
            modified = set((e.status.modified if e.status else []))
            for f in sorted(e.local.rglob("*")):
                if not f.is_file() or ".git" in f.relative_to(e.local).parts:
                    continue
                rel = f.relative_to(e.local).as_posix()
                if rel in (".gitattributes",):
                    continue
                out[rel] = {"path": rel, "size": f.stat().st_size, "local": str(f),
                            "modified": any(m.strip('"').endswith(rel) for m in modified)}
        if not e.new and (not e.cloned or sparse) and self.forge.has(forges.BROWSE_REMOTE):
            for t in self.tree(e.repo.full_name):
                if t["path"] != ".gitattributes" and t["path"] not in out:
                    out[t["path"]] = {"path": t["path"], "size": t["size"], "local": None, "modified": False}
        return [out[k] for k in sorted(out, key=lambda p: (p.count("/") == 0, p.lower()))]

    def load_locks(self, e: RepoEntry) -> list[dict]:
        e.locks = [] if e.new else self.forge.locks(e.repo.full_name)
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

    # --- folders inside a repo ------------------------------------------------------------------
    def tree(self, full_name: str) -> list[dict]:
        """The server's file list with real sizes: for a large (LFS) file the tree only knows the small pointer,
        so its size is read from the pointer (cached by blob id)."""
        import base64
        from concurrent.futures import ThreadPoolExecutor
        e = self.entries.get(full_name)
        tree = self.forge.tree(full_name, (e.repo.default_branch if e else "") or "main")
        cache_file = config_dir() / "lfs-sizes.json"
        try:
            cache = json.loads(cache_file.read_text("utf-8"))
        except (OSError, ValueError):
            cache = {}
        todo = [t for t in tree if 100 <= int(t.get("size") or 0) <= 200 and t.get("sha") and t["sha"] not in cache]

        def size_of(t):
            try:
                text = (self.forge.blob(full_name, t["sha"]) or b"").decode("utf-8", "replace")
                m = re.search(r"^size (\d+)$", text, re.M)
                return t["sha"], int(m.group(1)) if m and text.startswith("version https://git-lfs") else -1
            except Exception:
                return t["sha"], None
        if todo:
            with ThreadPoolExecutor(16) as ex:
                for sha, size in ex.map(size_of, todo):
                    if size is not None:
                        cache[sha] = size
            try:
                cache_file.write_text(json.dumps(cache), "utf-8")
            except OSError:
                pass
        for t in tree:
            real = cache.get(t.get("sha", ""))
            if real is not None and real >= 0:
                t["size"] = real
        return tree

    def folder_sizes(self, e: RepoEntry) -> dict[str, int]:
        """Top-level folders of a repo with their total size (TOP_FILES for the files at the top)."""
        sizes: dict[str, int] = {}
        for t in self.tree(e.repo.full_name):
            path = t["path"]
            if path in (".gitattributes", "README.md"):
                continue
            key = path.split("/", 1)[0] if "/" in path else TOP_FILES
            sizes[key] = sizes.get(key, 0) + int(t.get("size") or 0)
        return sizes

    def has_folders(self, e: RepoEntry) -> bool:
        if not self.forge.has(forges.BROWSE_REMOTE):
            return False   # plain git: the server can't list files, so download whole
        return any(k != TOP_FILES for k in self.folder_sizes(e))

    def folders(self, e: RepoEntry) -> list[str] | None:
        """Folders downloaded, or None when the whole repo is (or it isn't downloaded)."""
        return self.git.sparse_folders(e.local) if e.cloned else None

    def set_folders(self, e: RepoEntry, folders: list[str] | None) -> None:
        """Download exactly these folders; dropping a folder with unsaved changes is refused."""
        if e.cloned:
            current = self.folders(e)
            dropping = (set(current) if current is not None else {k for k in self.folder_sizes(e)}) - set(folders or [])
            if folders is not None and dropping:
                e.status = self.git.status(e.local)
                changed = [m for m in (e.status.modified if e.status else [])
                           if any((m.strip('"').split("/", 1)[0] if "/" in m else TOP_FILES) == d for d in dropping)]
                if changed:
                    raise LibraryError("These files have changes that aren't saved to the server: "
                                       + ", ".join(changed[:5]) + ". Save or discard them first.")
            with self._guard(e):
                self.git.set_folders(e.local, folders)
        else:
            self.ensure_cloned(e, folders)
        e.status = self.git.status(e.local)

    def ensure_path(self, e: RepoEntry, rel: str) -> bool:
        """Make sure the folder holding `rel` is downloaded. True when something new came down."""
        if not e.cloned:
            folder = rel.split("/", 1)[0] if "/" in rel else TOP_FILES
            self.ensure_cloned(e, [folder] if self.has_folders(e) else None)
            return True
        current = self.folders(e)
        if current is None:
            return False
        if not any(t["path"] == rel for t in self.tree(e.repo.full_name)):
            raise LibraryError(f"{rel} isn't in {e.repo.full_name} on the server.")
        folder = rel.rsplit("/", 1)[0] if "/" in rel else TOP_FILES
        if folder == TOP_FILES:
            if TOP_FILES in current:
                return False
        elif any(folder == c or folder.startswith(c + "/") for c in current if c != TOP_FILES):
            return False
        self.set_folders(e, current + [folder])
        return True

    def locate(self, path: Path) -> tuple[RepoEntry | None, str]:
        """Which library repo a path belongs to (downloaded or not), and the path inside it."""
        try:
            rel_lib = path.resolve().relative_to(self.settings.library_path.resolve())
        except ValueError:
            return None, ""
        parts = rel_lib.parts
        for e in self.entries.values():
            for f in [e] + e.forks:
                try:
                    inner = path.resolve().relative_to(f.local.resolve())
                    return f, inner.as_posix()
                except ValueError:
                    continue
        return None, "/".join(parts)

    def fetch_linked(self, e: RepoEntry, rel: str, _seen: set | None = None, _depth: int = 0) -> dict:
        """Download the files `rel` links to (and what they link to), from this repo or others in the library.
        Returns {"fetched": [...], "missing": [...]} as display paths."""
        seen = _seen if _seen is not None else set()
        out = {"fetched": [], "missing": []}
        src = e.local / rel
        if _depth > 8 or str(src) in seen or not src.is_file():
            return out
        seen.add(str(src))
        for ref in refs_mod.references(src):
            owner, inner = self.locate(ref)
            label = f"{owner.repo.full_name}/{inner}" if owner else str(ref)
            if not ref.is_file():
                if owner is None or not inner:
                    out["missing"].append(label)
                    continue
                try:
                    self.ensure_path(owner, inner)
                except (GitError, ForgeError, LibraryError) as err:
                    out["missing"].append(f"{label} ({err})")
                    continue
                (out["fetched"] if ref.is_file() else out["missing"]).append(label)
            if ref.is_file() and owner is not None:
                sub = self.fetch_linked(owner, inner, seen, _depth + 1)
                out["fetched"] += sub["fetched"]
                out["missing"] += sub["missing"]
        return out

    def ensure_cloned(self, e: RepoEntry, folders: list[str] | None = None) -> None:
        if e.cloned:
            return
        with self._guard(e):
            self.git.clone(e.repo.clone_url, e.local, folders)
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

    def shareable(self, e: RepoEntry, paths: list[Path] | None) -> list[Path] | None:
        """STEP is the master: drop native CAD files (they stay on this computer) and refuse changes to the
        read-only originals in _reference/. None means "every changed file" (after the same filtering)."""
        rels = ([p.relative_to(e.local).as_posix() for p in paths] if paths
                else [r.replace("deleted: ", "") for r in self.changed_files(e)])
        if not rels and self.git.count(e.local, "origin/main..HEAD"):
            return []   # nothing new, but an earlier save still has to be sent
        ref = [r for r in rels if is_reference(r)]
        if ref:
            self.git.run(e.local, "checkout", "--", *ref, check=False)   # put the originals back as they were
            raise LibraryError("Files in _reference/ are the read-only originals and can't be changed:\n"
                               + "\n".join(ref[:8]) + "\n\nThey've been put back. Save a STEP copy instead.")
        keep = [r for r in rels if not is_native(r)]
        if not keep:
            natives = [r for r in rels if is_native(r)]
            raise LibraryError("Only STEP files are shared. These stay on this computer:\n" + "\n".join(natives[:8])
                               + "\n\nUse Save & Commit (SolidCraft) or Save to CAD Library (Fusion), "
                               "which save the STEP for you.")
        return [e.local / r for r in keep]

    def unsent_save(self, e: RepoEntry) -> str:
        """The message of a save that is only on this computer or was never put up for approval ("" if none)."""
        if not e.cloned or not self.git.count(e.local, "origin/main..HEAD"):
            return ""
        branch = self.git.branch(e.local)
        if not self.git.unsent(e.local, branch):
            if not (self.forge.has(forges.PULLS) and branch == self.work_branch()) or self.forge.open_pull_from(e.repo.full_name, branch):
                return ""
        return self.git.run(e.local, "log", "-1", "--no-merges", "--format=%s", "origin/main..HEAD", check=False).strip()

    def design_set(self, e: RepoEntry, rel: str) -> list[str]:
        """Every file of one design: the same name in the same folder in any CAD format, plus its original
        in _reference/. Locking one locks them all, so nobody edits another format meanwhile."""
        p = Path(rel)
        folder = p.parent.as_posix()
        if is_reference(rel):
            folder = folder.split("/", 1)[1] if "/" in folder else ""
        stem = p.stem.lower()
        homes = {folder, f"{REFERENCE_DIR}/{folder}" if folder and folder != "." else REFERENCE_DIR}
        homes = {h if h != "." else "" for h in homes}
        tracked = self.git.run(e.local, "ls-files", "-z", check=False).split("\0") if e.cloned else []
        def where(x: str) -> str:
            d = Path(x).parent.as_posix()
            return "" if d == "." else d
        out = sorted({x for x in tracked if x and Path(x).stem.lower() == stem
                      and Path(x).suffix.lower() in _LFS_LOCKABLE and where(x) in homes} | {rel})
        return out or [rel]

    def check_save(self, e: RepoEntry, paths: list[Path] | None = None) -> list[str]:
        """Refuse a save that would undo a newer version on main (you started from an older copy) or touch a CAD
        file someone else has locked. CAD files you change but haven't locked get locked for you first."""
        main = e.repo.default_branch or "main"
        self.git.run(e.local, "fetch", "origin", main, check=False)
        unmerged = self.git.run(e.local, "diff", "--name-only", "--diff-filter=U", check=False).split()
        if unmerged:
            raise LibraryError("These files are half-merged and can't be saved until that's sorted out:\n"
                               + "\n".join(unmerged) + "\n\nUse Take the latest, or ask an Approver for help.")
        if paths:
            rels = [p.relative_to(e.local).as_posix() for p in paths]
        else:
            rels = [r.replace("deleted: ", "") for r in self.changed_files(e)]
        base = self.git.run(e.local, "merge-base", "HEAD", f"origin/{main}", check=False).strip()
        stale, locked, to_lock = [], [], []
        locks = {l["path"]: l for l in self.forge.locks(e.repo.full_name)}
        for rel in rels:
            existed = bool(base) and bool(self.git.run(e.local, "rev-parse", "--verify", "--quiet", f"{base}:{rel}",
                                                       check=False).strip())
            if existed and self.git.run(e.local, "diff", "--name-only", base, f"origin/{main}", "--", rel, check=False).strip():
                who, when, msg = (self.git.run(e.local, "log", "-1", "--format=%an%x09%ad%x09%s", "--date=format:%Y-%m-%d %H:%M",
                                               f"origin/{main}", "--", rel, check=False).strip().split("\t") + ["", "", ""])[:3]
                stale.append({"path": rel, "who": who, "when": when, "message": msg})
            if Path(rel).suffix.lower() in _LFS_LOCKABLE and existed:
                for member in self.design_set(e, rel):
                    owner = (locks.get(member) or {}).get("owner", "")
                    if owner and owner != self.login:
                        locked.append({"path": member, "owner": owner})
                    elif not owner and member not in to_lock:
                        to_lock.append(member)
        if stale or locked:
            raise SaveBlocked(stale, locked)
        taken = []
        for rel in to_lock:
            try:
                self.git.lock(e.local, rel)
                taken.append(rel)
            except GitError as err:
                if not self.forge.has(forges.PULLS) and any(w in str(err).lower() for w in ("not supported", "404", "locking")):
                    continue   # plain git server without lock support: save without a lock
                raise LibraryError(f"Couldn't lock {rel} before saving: {err}")
        return taken

    def save_as_copy(self, e: RepoEntry, rel: str) -> str:
        """Keep my edited version beside the newer one: rename mine to '<name> (<me> <date>)<ext>', then
        put the file back as it was so pulling brings in the newer version."""
        import datetime
        src = e.local / rel
        stamp = datetime.date.today().isoformat()
        dst = src.with_name(f"{src.stem} ({self.login} {stamp}){src.suffix}")
        n = 2
        while dst.exists():
            dst = src.with_name(f"{src.stem} ({self.login} {stamp} {n}){src.suffix}")
            n += 1
        src.rename(dst)
        self.git.run(e.local, "checkout", "--", rel, check=False)
        return dst.relative_to(e.local).as_posix()

    def discard_mine(self, e: RepoEntry, rel: str) -> str:
        """Drop my edit of rel (kept in <library>/_discarded just in case) and take the latest."""
        import datetime
        import shutil
        src = e.local / rel
        keep = self.settings.library_path / "_discarded" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S") / e.repo.full_name / rel
        keep.parent.mkdir(parents=True, exist_ok=True)
        if src.exists():
            shutil.copy2(src, keep)
        self.git.run(e.local, "checkout", "--", rel, check=False)
        return str(keep)

    def commit(self, e: RepoEntry, message: str, paths: list[Path] | None = None) -> str | bool:
        """Commit and push. Returns False (nothing to commit), "pushed" (main updated) or "proposed"
        (on the work branch, in a change request waiting for approval)."""
        message = message.strip()
        if not message:
            raise LibraryError("Say what changed before committing.")
        paths = self.shareable(e, paths)
        taken = self.check_save(e, paths)
        # a copy already on the work branch pushes there, so it still needs approving
        approval = self.needs_approval(e) or (self.forge.has(forges.PULLS) and self.git.branch(e.local) == self.work_branch())
        branch = self.work_branch() if approval else "main"
        with self._guard(e):
            try:
                done = self.git.commit_and_push(e.local, message, paths, branch=branch)
            except GitError as err:
                if approval or not self.git.refused_as_protected(err) or not self.forge.has(forges.PULLS):
                    raise
                # main turned out to be protected: send the same save for approval instead
                approval, branch = True, self.work_branch()
                self.git.use_branch(e.local, branch)
                self.git.push(e.local)
                done = True
        e.status = self.git.status(e.local)
        if not approval:
            for rel in taken:   # locked only for this save: free it again now main has it
                try:
                    self.git.unlock(e.local, rel)
                except GitError:
                    pass
            return "pushed" if done else False
        rels = [str(p.relative_to(e.local)) for p in (paths or [])]
        pr = self.forge.open_pull_from(e.repo.full_name, branch)
        if not done:
            # nothing new to commit, but unapproved work on the branch with no open request (e.g. withdrawn):
            # offer it again
            if not self.git.count(e.local, "origin/main..HEAD") or (pr and not self.git.unsent(e.local, branch)):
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
            except (ForgeError, ValueError):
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
        except ForgeError:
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
            except ForgeError:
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
                    "can_approve": self._can_approve(e.repo.full_name),
                    "self_approve": author == self.login and self._can_approve(e.repo.full_name),
                    "status": ("sent back" if sent_back else "approved" if approved else "waiting for approval"),
                    "notes": "\n".join(f"{r.get('user', {}).get('login', '')}: {r.get('body', '')}"
                                        for r in sent_back if r.get("body")),
                })
        for c in out:
            c["problems"] = self.change_problems(c) if c["can_approve"] and c["status"] != "sent back" else []
        out.sort(key=lambda c: c["updated"], reverse=True)
        return out

    def change_problems(self, c: dict) -> list[str]:
        """Why a change can't safely go into main: it conflicts, or it started from an older version of a file
        that someone else has since changed on main (approving would roll their work back)."""
        problems = []
        if c.get("mergeable") is False:
            problems.append("It conflicts with newer changes on main.")
        base = c.get("base") or ""
        if base and base != "main":
            try:
                files = self.forge.pull_files(c["repo"], c["number"])
                old = {t["path"]: t["sha"] for t in self.forge.tree(c["repo"], base)}
                now = {t["path"]: t["sha"] for t in self.forge.tree(c["repo"], "main")}
            except ForgeError:
                return problems
            for f in files:
                path = f.get("previous_filename") or f["filename"]
                if f.get("status") == "added" or path not in old:
                    continue
                if old.get(path) != now.get(path):
                    problems.append(f"{path} was changed on main after this change was started. Approving would "
                                    "undo that. Send it back so the author starts from the latest.")
        return problems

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

    def changed_files(self, e: RepoEntry) -> list[str]:
        """Every new, changed or deleted file in the downloaded copy (what Save changes will commit)."""
        out = []
        for line in self.git.run(e.local, "status", "--porcelain", "--untracked-files=all").splitlines():
            path = line[3:].strip().strip('"')
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            if path and not path.startswith("_bridge/"):
                out.append(("deleted: " if line[:2].strip() == "D" else "") + path)
        return out

    def approve(self, c: dict, note: str = "") -> str:
        if not c.get("can_approve"):
            raise LibraryError("Only people allowed to approve in this project can approve changes.")
        problems = self.change_problems(c)
        if problems:
            raise LibraryError("Not approved:\n" + "\n".join(problems))
        if c.get("self_approve"):
            # platforms never count an approval of your own change; an approver merges it as an override
            self.forge.comment(c["repo"], c["number"], f"Self-approved by {self.login}." + (f"\n\n{note}" if note else ""))
            try:
                self.forge.merge(c["repo"], c["number"], c["title"] + " (self-approved)", note, force=True)
            except ForgeError as err:
                raise LibraryError("The server didn't let you merge your own change (that needs admin rights "
                                   f"on the project). Ask another approver.\n\n{err}")
            self._release_change_locks(c)
            return f"{c['repo']}: self-approved, main updated."
        self.forge.review(c["repo"], c["number"], "APPROVED", note or "Approved")
        self.forge.merge(c["repo"], c["number"], c["title"], note)
        self._release_change_locks(c)
        return f"{c['repo']}: approved, main updated."

    def _release_change_locks(self, c: dict) -> None:
        """Once a change is in main, its author's locks on those files are released."""
        try:
            paths = {f["filename"] for f in self.forge.pull_files(c["repo"], c["number"])}
            for l in self.forge.locks(c["repo"]):
                if l["path"] in paths and l["owner"] == c["author"]:
                    try:
                        self.forge.force_unlock(c["repo"], l["id"])
                    except ForgeError:
                        pass
        except ForgeError:
            pass

    def send_back(self, c: dict, note: str) -> str:
        if not note.strip():
            raise LibraryError("Say why it's going back, so the author knows what to change.")
        self.forge.review(c["repo"], c["number"], "REQUEST_CHANGES", note.strip())
        return f"{c['repo']}: sent back to {c['author']}."

    def withdraw(self, c: dict) -> str:
        self.forge.edit_pull(c["repo"], c["number"], state="closed")
        return f"{c['repo']}: change request withdrawn."

    def is_approver(self, e: RepoEntry) -> bool:
        return self.forge.has(forges.APPROVALS) and self._can_approve(e.repo.full_name)

    def break_lock(self, e: RepoEntry, rel: str) -> str:
        """An Approver releases someone else's lock (they left, or forgot it)."""
        if not self.is_approver(e):
            raise LibraryError("Only approvers can break someone else's lock.")
        lock = next((l for l in self.forge.locks(e.repo.full_name) if l["path"] == rel), None)
        if not lock:
            return f"{rel} isn't locked."
        self.forge.force_unlock(e.repo.full_name, lock["id"])
        return f"Released {lock['owner']}'s lock on {rel}."

    def expire_locks(self, days: int) -> list[str]:
        """Release locks older than `days` in repos where I'm an Approver. Returns what was released."""
        import datetime
        if days <= 0:
            return []
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
        out = []
        for e in list(self.entries.values()):
            if e.repo.fork or not self.is_approver(e):
                continue
            for l in self.forge.locks(e.repo.full_name):
                try:
                    when = datetime.datetime.fromisoformat(l["locked_at"].replace("Z", "+00:00"))
                except (ValueError, KeyError, AttributeError):
                    continue
                if when < cutoff:
                    try:
                        self.forge.force_unlock(e.repo.full_name, l["id"])
                        out.append(f"{e.repo.full_name}/{l['path']} ({l['owner']}, locked {when:%Y-%m-%d})")
                    except ForgeError:
                        pass
        return out

    def lock_file(self, e: RepoEntry, rel: str) -> str:
        """Lock the design: this file and the same design in its other formats (and its _reference original)."""
        self.ensure_cloned(e)
        members = self.design_set(e, rel)
        owners = {l["path"]: l["owner"] for l in self.forge.locks(e.repo.full_name)}
        theirs = [(m, owners[m]) for m in members if owners.get(m) and owners[m] != self.login]
        if theirs:
            raise LibraryError(f"{rel} is locked by {theirs[0][1]}" +
                               (f" (through {theirs[0][0]})." if theirs[0][0] != rel else "."))
        done = []
        for m in members:
            if owners.get(m) == self.login:
                continue
            try:
                self.git.lock(e.local, m)
                done.append(m)
            except GitError as err:
                if "already" in str(err).lower():
                    continue
                for d in done:   # all or nothing
                    try:
                        self.git.unlock(e.local, d)
                    except GitError:
                        pass
                raise
        if not done:
            return f"{rel} is already locked by you."
        return f"Locked {rel}" + (f" and {len(members) - 1} other format(s) of it." if len(members) > 1 else ".")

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
        mine = {l["path"] for l in self.forge.locks(e.repo.full_name) if force or l["owner"] == self.login}
        out = []
        for m in self.design_set(e, rel):
            if m in mine or m == rel:
                try:
                    out.append(self.git.unlock(e.local, m, force))
                except GitError as err:
                    if m == rel and "no matching locks" not in str(err).lower() and "not locked" not in str(err).lower():
                        raise
        return f"Unlocked {rel}" + (f" and {len(out) - 1} other format(s)." if len(out) > 1 else ".")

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
