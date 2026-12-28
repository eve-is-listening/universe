"""Everything that is GitHub and not git sits behind this one interface.

The local implementation stores these things as files. A later implementation talks to the GitHub API.

Identity: every item carries `by`, the account that created it as reported by the platform itself (on
GitHub the numeric id of the user or app behind the API object, never a display name or anything inside
the text). The engine only ever trusts items whose `by` equals `platform.me`; the name of the being that
spoke is in `author`, which the engine wrote itself.
"""

import json
import shutil
from abc import ABC, abstractmethod
from pathlib import Path

from . import gitutil

REACTIONS = ["+1", "-1", "laugh", "hooray", "confused", "heart", "rocket", "eyes"]


class PlatformError(RuntimeError):
    def __init__(self, message: str, *, uncertain: bool = False, status: int = 0, limited: bool = False):
        super().__init__(message)
        self.limited = limited  # the host wants to be asked less: nothing more is asked of it in this run
        self.uncertain = uncertain  # no answer that says whether the host carried out the request
        self.status = status  # the host's own status where it gave one


class Unread(PlatformError):
    """What the world itself said in a repository could not be read: nobody may act on a world with its own words cut out."""

    def __init__(self, repo: str):
        super().__init__(f"the remembered comments of {repo} could not be read")
        self.repo = repo


class Platform(ABC):
    me: str  # the identity the tick acts under

    @abstractmethod
    def path(self, repo: str) -> Path:
        """The working copy of a repository."""

    @abstractmethod
    def create_repository(self, repo: str, description: str) -> None: ...

    @abstractmethod
    def archive_repository(self, repo: str, archived: bool = True) -> None: ...

    @abstractmethod
    def repository(self, repo: str) -> dict:
        """{'description', 'topics', 'archived'}"""

    @abstractmethod
    def set_about(self, repo: str, description: str, topics: list[str]) -> None: ...

    @abstractmethod
    def open_thread(self, repo: str, kind: str, author: str, title: str, body: str, **extra) -> int:
        """Open an issue, a discussion or a pull request (kind 'issue', 'discussion', 'pull')."""

    @abstractmethod
    def thread(self, repo: str, number: int) -> dict | None: ...

    @abstractmethod
    def threads(self) -> list[dict]:
        """All threads of all repositories, oldest first."""

    @abstractmethod
    def comment(self, repo: str, number: int, author: str, body: str) -> None: ...

    @abstractmethod
    def react(self, repo: str, number: int, author: str, emoji: str) -> None: ...

    @abstractmethod
    def review(self, repo: str, number: int, author: str, verdict: str, body: str) -> None: ...

    @abstractmethod
    def close_thread(self, repo: str, number: int, state: str) -> None: ...

    @abstractmethod
    def merge_pull(self, repo: str, number: int, when: int) -> bool:
        """Merge a pull request's head (or legacy branch) into main. False means a conflict or changed proposal; nothing is merged."""

    @abstractmethod
    def create_release(self, repo: str, author: str, title: str, body: str) -> str: ...

    @abstractmethod
    def publish_page(self, repo: str, text: str) -> None: ...

    @abstractmethod
    def sync(self, repo: str) -> None:
        """Make local commits of a repository visible on the platform (a push; nothing to do locally)."""

    @abstractmethod
    def snapshot(self, target: Path) -> None:
        """Write the whole world as a `LocalPlatform` root into `target`: a copy to rehearse on, holding no key."""


class LocalPlatform(Platform):
    def __init__(self, root: Path, me: str = gitutil.TICK):
        self.root = Path(root)
        self.me = me

    def stranger(self, login: str) -> "LocalPlatform":
        """The same platform as seen by another account. Used to simulate outsiders."""
        return LocalPlatform(self.root, me=login)

    def path(self, repo: str) -> Path:
        return self.root / "repos" / repo

    def _meta(self, repo: str) -> Path:
        return self.root / "platform" / repo

    def _read(self, file: Path) -> dict:
        return json.loads(file.read_text())

    def _write(self, file: Path, data: dict) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")

    def _open(self, repo: str) -> None:
        if self.repository(repo)["archived"]:
            raise PlatformError(f"{repo} is archived and read-only")

    def create_repository(self, repo: str, description: str) -> None:
        if self.path(repo).exists():
            raise PlatformError(f"{repo} exists")
        gitutil.init(self.path(repo))
        self._write(self._meta(repo) / "repo.json", {"description": description, "topics": [], "archived": False})

    def archive_repository(self, repo: str, archived: bool = True) -> None:
        self._write(self._meta(repo) / "repo.json", self.repository(repo) | {"archived": archived})

    def repository(self, repo: str) -> dict:
        return self._read(self._meta(repo) / "repo.json")

    def set_about(self, repo: str, description: str, topics: list[str]) -> None:
        self._open(repo)
        self._write(self._meta(repo) / "repo.json", self.repository(repo) | {"description": description, "topics": topics})

    def _thread_file(self, repo: str, number: int) -> Path:
        return self._meta(repo) / "threads" / f"{number}.json"

    def open_thread(self, repo: str, kind: str, author: str, title: str, body: str, **extra) -> int:
        self._open(repo)
        number = len(list((self._meta(repo) / "threads").glob("*.json"))) + 1
        data = {"repo": repo, "number": number, "kind": kind, "by": self.me, "author": author, "title": title,
                "body": body, "state": "open", "comments": [], "reactions": [], "reviews": []} | extra  # fmt: skip
        self._write(self._thread_file(repo, number), data)
        return number

    def thread(self, repo: str, number: int) -> dict | None:
        file = self._thread_file(repo, number)
        return self._read(file) if file.exists() else None

    def threads(self) -> list[dict]:
        files = (self.root / "platform").glob("*/threads/*.json")
        return sorted((self._read(f) for f in files), key=lambda t: (t.get("opened", 0), t["repo"], t["number"]))

    def _update(self, repo: str, number: int, key: str, item: dict) -> None:
        self._open(repo)
        data = self.thread(repo, number)
        data[key].append(item | {"by": self.me})
        self._write(self._thread_file(repo, number), data)

    def comment(self, repo: str, number: int, author: str, body: str) -> None:
        self._update(repo, number, "comments", {"author": author, "body": body})

    def react(self, repo: str, number: int, author: str, emoji: str) -> None:
        self._update(repo, number, "reactions", {"author": author, "emoji": emoji})

    def review(self, repo: str, number: int, author: str, verdict: str, body: str) -> None:
        self._update(repo, number, "reviews", {"author": author, "verdict": verdict, "body": body})

    def close_thread(self, repo: str, number: int, state: str) -> None:
        self._write(self._thread_file(repo, number), self.thread(repo, number) | {"state": state})

    def merge_pull(self, repo: str, number: int, when: int) -> bool:
        self._open(repo)
        pull, path = self.thread(repo, number), self.path(repo)
        try:
            gitutil.git(path, "merge", "-q", "--no-ff", "-m", f"merge pull request {number}", pull.get("head", pull["branch"]), when=when)
        except gitutil.GitError:
            gitutil.git(path, "merge", "--abort", check=False)
            return False
        return True

    def create_release(self, repo: str, author: str, title: str, body: str) -> str:
        self._open(repo)
        tag = f"v{len(list((self._meta(repo) / 'releases').glob('*.json'))) + 1}"
        self._write(self._meta(repo) / "releases" / f"{tag}.json", {"by": self.me, "author": author, "title": title, "body": body})
        gitutil.git(self.path(repo), "tag", tag)
        return tag

    def publish_page(self, repo: str, text: str) -> None:
        self._open(repo)
        page = self._meta(repo) / "page.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(text + "\n")

    def sync(self, repo: str) -> None:
        pass

    def snapshot(self, target: Path) -> None:
        for part in ("repos", "platform"):
            shutil.copytree(self.root / part, target / part, symlinks=True)
