"""Git and Git LFS through the command line. The token rides in an http.extraHeader, never in a URL
or a saved remote, so nothing on disk holds it."""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import GITATTRIBUTES, GITIGNORE

TOP_FILES = "."   # in a folder list: the files at the top of the repo


class GitError(Exception):
    pass


def _no_window() -> dict:
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def _extend_path() -> None:
    """Apps started from Finder / the Start menu get a minimal PATH; add where Git and Git LFS usually live."""
    home = Path.home()
    if sys.platform == "win32":
        pf = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        extra = [str(Path(b) / s) for b in pf if b for s in ("Git\\cmd", "Git\\mingw64\\bin", "Git LFS",
                                                              "Programs\\Git\\cmd")]
    else:
        extra = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", str(home / ".local/bin"),
                 "/home/linuxbrew/.linuxbrew/bin", "/opt/local/bin"]
    parts = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(parts + [d for d in extra if d not in parts and os.path.isdir(d)])


_extend_path()


def find_git() -> str | None:
    return shutil.which("git")


def check_tools() -> list[str]:
    """What's missing, in words a person can act on."""
    problems = []
    if not find_git():
        problems.append("Git is not installed. Install Git (Windows: git-scm.com, includes Git LFS; macOS: `brew install git git-lfs`; Linux: your package manager).")
        return problems
    r = subprocess.run(["git", "lfs", "version"], capture_output=True, text=True, **_no_window())
    if r.returncode != 0:
        problems.append("Git LFS is not installed. Windows: reinstall Git with LFS ticked; macOS: `brew install git-lfs`; Linux: install the git-lfs package.")
    return problems


@dataclass
class Status:
    cloned: bool
    modified: list[str]
    ahead: int
    behind: int
    branch: str = "main"

    @property
    def label(self) -> str:
        if not self.cloned:
            return "not downloaded"
        parts = []
        if self.modified:
            parts.append(f"{len(self.modified)} changed")
        if self.ahead and self.branch != "main":
            parts.append("waiting for approval")
        elif self.ahead:
            parts.append(f"{self.ahead} to push")
        if self.behind:
            parts.append(f"{self.behind} to pull")
        return ", ".join(parts) or "up to date"


class Git:
    def __init__(self, token: str | None, user_name: str, user_email: str, login: str = ""):
        self.token = token
        self.login = login
        self.user_name = user_name or "SolidCraft user"
        self.user_email = user_email or "noreply@cad.local"

    def _base(self) -> list[str]:
        args = ["git", "-c", f"user.name={self.user_name}", "-c", f"user.email={self.user_email}",
                "-c", "core.quotepath=off", "-c", "lfs.locksverify=true"]
        if self.token:
            # Basic with the token as password: accepted by Gitea for git and for the LFS API.
            cred = base64.b64encode(f"{self.login or 'token'}:{self.token}".encode()).decode()
            args += ["-c", f"http.extraHeader=Authorization: Basic {cred}"]
        return args

    def run(self, cwd: Path | None, *args: str, check: bool = True, input: str | None = None) -> str:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
        r = subprocess.run(self._base() + list(args), cwd=str(cwd) if cwd else None, capture_output=True, input=input,
                           text=True, encoding="utf-8", errors="replace", env=env, **_no_window())
        if check and r.returncode != 0:
            msg = (r.stderr or r.stdout).strip()
            if self.token:
                msg = msg.replace(self.token, "***")
            msg = re.sub(r"Basic [A-Za-z0-9+/=]+", "Basic ***", msg)
            raise GitError(msg or f"git {' '.join(args)} failed")
        return r.stdout

    # --- repo life cycle ---
    def clone(self, url: str, dest: Path, folders: list[str] | None = None) -> None:
        """Download a repo. With `folders`, only those folders come down (TOP_FILES for the files at the top
        of the repo): a sparse checkout, so the rest of a big repo stays on the server."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        if folders is None:
            self.run(None, "clone", url, str(dest))
            self.ensure_lfs(dest)
            return
        self.run(None, "clone", "--no-checkout", url, str(dest))
        self.run(dest, "lfs", "install", "--local", "--force")
        self._apply_folders(dest, folders)
        branch = self.run(dest, "symbolic-ref", "--short", "HEAD", check=False).strip() or "main"
        r = subprocess.run(self._base() + ["checkout", branch], cwd=str(dest), capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           env=dict(os.environ, GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0"), **_no_window())
        if r.returncode != 0:
            self.run(dest, "checkout", branch)   # raises with the message
        self.ensure_lfs(dest)

    # --- per-folder (sparse) downloads ---
    def sparse_folders(self, repo: Path) -> list[str] | None:
        """The folders downloaded (TOP_FILES = the files at the top), or None when the whole repo is."""
        if self.run(repo, "config", "--get", "core.sparseCheckout", check=False).strip() != "true":
            return None
        return [l for l in self.run(repo, "config", "--get-all", "cadlib.folder", check=False).splitlines() if l]

    def set_folders(self, repo: Path, folders: list[str] | None) -> None:
        """Download exactly these folders (None: everything). Folders dropped from the list leave the disk."""
        if folders is None:
            self.run(repo, "sparse-checkout", "disable")
            self.run(repo, "config", "--unset-all", "cadlib.folder", check=False)
            self.run(repo, "config", "--unset", "lfs.fetchinclude", check=False)
        else:
            self._apply_folders(repo, folders)
        self.ensure_lfs(repo)

    def _apply_folders(self, repo: Path, folders: list[str]) -> None:
        folders = sorted({f.strip("/") for f in folders if f.strip("/")})
        top = [l for l in self.run(repo, "ls-tree", "--name-only", "--full-tree", "HEAD", check=False).splitlines()
               if l and self.run(repo, "cat-file", "-t", f"HEAD:{l}", check=False).strip() == "blob"]
        keep = [".gitattributes", "README.md"] + (top if TOP_FILES in folders else [])
        esc = lambda s: re.sub(r"([*?\[\]!#\\])", r"\\\1", s)
        pats = [f"/{esc(n)}" for n in keep] + [f"/{esc(f)}/" for f in folders if f != TOP_FILES]
        self.run(repo, "sparse-checkout", "set", "--no-cone", "--stdin", input="\n".join(pats) + "\n")
        self.run(repo, "config", "--unset-all", "cadlib.folder", check=False)
        for f in folders:
            self.run(repo, "config", "--add", "cadlib.folder", f)
        inc = [n for n in keep] + [f"{f}/**" for f in folders if f != TOP_FILES]
        self.run(repo, "config", "lfs.fetchinclude", ",".join(i.replace(",", "?") for i in inc))

    def init_new(self, url: str, dest: Path, readme_title: str) -> None:
        """A new repo: .gitattributes for LFS and locking, a README, pushed as main."""
        dest.mkdir(parents=True, exist_ok=True)
        self.run(dest, "init", "-b", "main")
        self.run(dest, "lfs", "install", "--local")
        (dest / ".gitattributes").write_text(GITATTRIBUTES, "utf-8")
        (dest / ".gitignore").write_text(GITIGNORE, "utf-8")
        readme = dest / "README.md"
        if not readme.exists():
            readme.write_text(f"# {readme_title}\n", "utf-8")
        self.run(dest, "add", "-A")
        self.run(dest, "commit", "-m", "New CAD project")
        self.run(dest, "remote", "add", "origin", url)
        self.run(dest, "push", "-u", "origin", "main")

    def ensure_lfs(self, repo: Path) -> None:
        """Set up Git LFS in the repo and download every large file; placeholders left behind are an error."""
        self.run(repo, "lfs", "install", "--local", "--force")
        self.run(repo, "lfs", "pull")
        rows = [l.split(" ", 2) for l in self.run(repo, "lfs", "ls-files", check=False).splitlines()]
        missing = [r[2] for r in rows if len(r) == 3 and r[1] == "-"]   # "-" = only the pointer; "*" = the real file
        missing = [m for m in missing if (repo / m).is_file()]   # left out of a per-folder download: fine
        if missing:
            raise GitError("These files are still placeholders (not downloaded): " + ", ".join(missing[:5]))

    def add_upstream(self, repo: Path, url: str) -> None:
        names = self.run(repo, "remote").split()
        if "upstream" in names:
            self.run(repo, "remote", "set-url", "upstream", url)
        else:
            self.run(repo, "remote", "add", "upstream", url)

    # --- everyday work ---
    def fetch(self, repo: Path) -> None:
        self.run(repo, "fetch", "--all", "--prune", check=False)

    def branch(self, repo: Path) -> str:
        return self.run(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False).strip() or "main"

    def use_branch(self, repo: Path, name: str) -> None:
        """Work on `name` from now on; uncommitted changes come along."""
        if self.branch(repo) == name:
            return
        # commits that main refused (or that never got sent) belong to the work branch too
        stuck = self.branch(repo) == "main" and self.count(repo, "origin/main..main") > 0
        exists = self.run(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False).strip()
        if exists:
            self.run(repo, "switch", name)
            if stuck:
                try:
                    self.run(repo, "merge", "--no-edit", "main")
                except GitError:
                    self.run(repo, "merge", "--abort", check=False)
                    self.run(repo, "switch", "main", check=False)
                    raise GitError("This save changes the same files as your change that is still waiting for approval. "
                                   "Ask an approver to decide on that one first. Your save is kept on this computer.")
        else:
            self.run(repo, "switch", "-c", name)
        if stuck:
            self.run(repo, "branch", "-f", "main", "origin/main")

    def count(self, repo: Path, revs: str) -> int:
        """How many commits are in a range such as origin/main..HEAD (0 when a side doesn't exist)."""
        n = self.run(repo, "rev-list", "--count", revs, "--", check=False).strip()
        return int(n) if n.isdigit() else 0

    def unsent(self, repo: Path, branch: str) -> bool:
        """True when HEAD has commits that the server's copy of the branch doesn't."""
        if not self.run(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}", check=False).strip():
            return True
        return self.count(repo, f"origin/{branch}..HEAD") > 0

    @staticmethod
    def refused_as_protected(err: Exception) -> bool:
        """The server turned the push down because the branch is protected (Gitea, GitHub and GitLab wording)."""
        t = str(err).lower()
        return "protected branch" in t or "gh006" in t or "gh013" in t

    def pull(self, repo: Path) -> str:
        """Bring the latest main in. On a work branch, main is merged into it (approved work arrives)."""
        b = self.branch(repo)
        if b == "main":
            out = self.run(repo, "pull", "--ff-only", "origin", "main")
        else:
            self.run(repo, "fetch", "origin", "main")
            try:
                out = self.run(repo, "merge", "--no-edit", "origin/main")
            except GitError:
                self.run(repo, "merge", "--abort", check=False)
                raise GitError("The latest main changes the same files as your unapproved changes. "
                               "Ask an approver to decide on your waiting change first.")
        self.ensure_lfs(repo)
        return out

    def merge_upstream(self, repo: Path) -> str:
        """Bring a fork up to date with the repo it was forked from."""
        self.run(repo, "fetch", "upstream")
        out = self.run(repo, "merge", "--ff-only", "upstream/main")
        self.ensure_lfs(repo)
        return out

    def commit_and_push(self, repo: Path, message: str, paths: list[Path] | None = None,
                        branch: str = "main") -> bool:
        """Commit what changed (or just `paths`) and push to `branch`. False when there was nothing to commit."""
        if branch != "main":
            self.use_branch(repo, branch)
        if paths is not None:
            for p in paths:
                if p.exists():
                    self.run(repo, "add", "--", str(p.relative_to(repo)))
        else:
            self.run(repo, "add", "-A")
        if not self.run(repo, "diff", "--cached", "--name-only").strip():
            return False
        self.run(repo, "commit", "-m", message)
        if branch == "main":
            self.push(repo)
        else:
            self.run(repo, "push", "-u", "origin", f"HEAD:refs/heads/{branch}")
        return True

    def push(self, repo: Path) -> None:
        if self.branch(repo) != "main":
            self.run(repo, "push", "-u", "origin", f"HEAD:refs/heads/{self.branch(repo)}")
            return
        try:
            self.run(repo, "push", "origin", "HEAD:main")
        except GitError as e:
            if "rejected" in str(e) or "fetch first" in str(e) or "non-fast-forward" in str(e):
                self.run(repo, "pull", "--rebase", "origin", "main")
                self.run(repo, "push", "origin", "HEAD:main")
            else:
                raise

    def status(self, repo: Path) -> Status:
        if not (repo / ".git").exists():
            return Status(False, [], 0, 0)
        mod = [l[3:] for l in self.run(repo, "status", "--porcelain").splitlines() if l.strip()]
        ahead = behind = 0
        counts = self.run(repo, "rev-list", "--left-right", "--count", "HEAD...origin/main", check=False).split()
        if len(counts) == 2:
            ahead, behind = int(counts[0]), int(counts[1])
        return Status(True, mod, ahead, behind, self.branch(repo))

    def log(self, repo: Path, path: str | None = None, n: int = 30) -> list[dict]:
        args = ["log", f"-{n}", "--date=short", "--pretty=format:%h%x1f%ad%x1f%an%x1f%s"]
        if path:
            args += ["--", path]
        out = self.run(repo, *args, check=False)
        rows = []
        for line in out.splitlines():
            h, d, a, s = (line.split("\x1f") + ["", "", "", ""])[:4]
            rows.append({"hash": h, "date": d, "author": a, "message": s})
        return rows

    # --- locks ---
    def lock(self, repo: Path, rel: str) -> str:
        return self.run(repo, "lfs", "lock", "--", rel).strip()

    def unlock(self, repo: Path, rel: str, force: bool = False) -> str:
        args = ["lfs", "unlock"] + (["--force"] if force else []) + ["--", rel]
        return self.run(repo, *args).strip()
