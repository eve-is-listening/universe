"""Thin wrapper around the git command line. Identity and dates never come from the machine."""

import os
import subprocess
from pathlib import Path

DOMAIN = "eve.invalid"
TICK = "tick"


class GitError(RuntimeError):
    pass


def git(repo: Path, *args: str, author: str | None = None, when: int | None = None, check: bool = True) -> str:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "TZ": "UTC",
        "LC_ALL": "C",
        "GIT_AUTHOR_NAME": author or TICK,
        "GIT_AUTHOR_EMAIL": f"{author or TICK}@{DOMAIN}",
        "GIT_COMMITTER_NAME": TICK,
        "GIT_COMMITTER_EMAIL": f"{TICK}@{DOMAIN}",
    }
    if when is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{when} +0000"
    run = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True)
    if check and run.returncode:
        raise GitError(f"git {' '.join(args)}: {run.stderr.strip()}")
    return run.stdout.strip()


def init(repo: Path) -> None:
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")


def commit(repo: Path, paths: list[str], message: str, author: str | None, when: int) -> str:
    """Commit exactly the given paths (possibly none) and return the new head."""
    if paths:
        git(repo, "add", "--", *paths)
    git(repo, "commit", "-q", "--allow-empty", "-m", message, author=author, when=when)
    return head(repo)


def head(repo: Path, ref: str = "main") -> str:
    return git(repo, "rev-parse", "--verify", "-q", ref, check=False)


def is_ancestor(repo: Path, old: str, new: str) -> bool:
    run = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", old, new],
        env={"PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
        capture_output=True,
    )
    return run.returncode == 0


def commits_between(repo: Path, old: str, new: str = "main") -> list[dict]:
    """Commits reachable from new but not from old, oldest first."""
    spec = f"{old}..{new}" if old else new
    out = git(repo, "log", "--reverse", "--format=%H%x1f%an%x1f%cn%x1f%ct%x1f%s", spec)
    keys = ("sha", "author", "committer", "time", "subject")
    return [dict(zip(keys, line.split("\x1f"), strict=True)) for line in out.splitlines() if line]


def changed_files(repo: Path, sha: str) -> list[str]:
    return git(repo, "show", "--name-only", "--format=", sha).splitlines()
