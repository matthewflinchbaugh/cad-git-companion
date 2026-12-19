"""Git platform connectors. `make()` builds the one an account uses."""
from __future__ import annotations

from .base import APPROVALS, BROWSE_REMOTE, CREATE, FORKS, PULLS, Forge, ForgeError, Repo

KINDS = {
    "gitea": "Gitea / Forgejo",
    "github": "GitHub",
    "gitlab": "GitLab",
    "plain": "Plain git server (list repo addresses)",
}


def make(kind: str, server: str, token: str | None, **options) -> Forge:
    if kind == "github":
        from .github import GitHub
        return GitHub(server, token, **options)
    if kind == "gitlab":
        from .gitlab import GitLab
        return GitLab(server, token, **options)
    if kind == "plain":
        from .plain import PlainGit
        return PlainGit(server, token, **options)
    from .gitea import Gitea
    return Gitea(server, token, **options)


__all__ = ["make", "KINDS", "Forge", "ForgeError", "Repo", "FORKS", "PULLS", "APPROVALS", "CREATE", "BROWSE_REMOTE"]
