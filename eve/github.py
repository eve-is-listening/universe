"""The platform on GitHub: the same interface as `LocalPlatform`, through the REST and GraphQL API and git.

One account acts for every being. `me` is the numeric id of that account as the API reports it, and `by` of
every item is the numeric id of the API object's author. Who speaks, and every field of the engine that GitHub
has no place for, is written by this adapter into the text of the item: a first line for human readers and, at
the very end, an HTML comment holding JSON. That block is read back only from items whose author id is `me`;
anything written by another account comes back with its real `by`, `author` "" and the state "open" or
"closed" as on GitHub, so that it is never interpreted. Feelings and decisions are comments in the same form.

Numbers: issues and pull requests share GitHub's number of the repository; a discussion is 100000 plus its
own number, so `repo#number` names exactly one thread, never changes and still fits the engine's handles of six
digits (as long as a repository has fewer than 100000 issues and pull requests).

The engine's ledger repository `profile` is the repository named like the account (its README is the profile
page); the working copy stays at `root/repos/profile`. A repository that already exists on the platform, such as
`universe` with the engine's code, is adopted by `create_repository`: cloned and set up, nothing in it rewritten.

Threads are read once per process and repository and then kept up to date from this adapter's own writes;
`refresh()` drops what is known. Foreign threads opened during a run are seen at the next process start; their comments are never read.

The token goes to the API in the Authorization header and to git in the environment, never into a URL, a
remote, git config on disk or an error message.
"""

import base64
import copy
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import gitutil
from .laws import PROFILE, UNIVERSE
from .platform import Platform, PlatformError, Unread

DISCUSSION = 100000
MARK, END = "\n\n<!-- eve ", " -->"
LINES = {"pull": "{author} proposes to {repo}", "child": "{author} wishes for a child with {repo}", "law": "{author} asks all to amend a law",
         "discussion": "{author} opens a conversation", "issue": "{author} notes"}  # fmt: skip
PLAIN = ("repo", "number", "by", "title", "body", "comments", "reactions", "reviews")  # everything else of a thread is in the block
AUTHOR = "author { ... on User { databaseId } }"
COMMENTS = f"comments(first: 100, after: $after) {{ pageInfo {{ hasNextPage endCursor }} nodes {{ body {AUTHOR} }} }}"
DISCUSSION_FIELDS = f"id number title body closed {AUTHOR}"
Q_DISCUSSIONS = f"""query Discussions($owner: String!, $name: String!, $after: String) {{ repository(owner: $owner, name: $name) {{
  discussions(first: 100, after: $after) {{ pageInfo {{ hasNextPage endCursor }}
    nodes {{ {DISCUSSION_FIELDS} {COMMENTS.replace("after: $after", "after: null")} }} }} }} }}"""
Q_LOAD_DISCUSSIONS = f"""query LoadDiscussions($owner: String!, $name: String!, $category: ID!, $after: String) {{ repository(owner: $owner, name: $name) {{
  discussions(first: 100, categoryId: $category, after: $after) {{ pageInfo {{ hasNextPage endCursor }}
    nodes {{ {DISCUSSION_FIELDS} comments {{ totalCount }} }} }} }} }}"""
Q_OPEN_DISCUSSIONS = f"""query OpenDiscussions($owner: String!, $name: String!, $after: String) {{ repository(owner: $owner, name: $name) {{
  discussions(first: 100, after: $after, states: [OPEN], orderBy: {{field: CREATED_AT, direction: DESC}}) {{ pageInfo {{ hasNextPage endCursor }}
    nodes {{ {DISCUSSION_FIELDS} }} }} }} }}"""
Q_DISCUSSION = f"query Discussion($id: ID!) {{ node(id: $id) {{ ... on Discussion {{ {DISCUSSION_FIELDS} comments {{ totalCount }} }} }} }}"
Q_COMMENT_NODES = f"""query CommentNodes($ids: [ID!]!) {{ nodes(ids: $ids) {{
  ... on IssueComment {{ id body {AUTHOR} }} ... on DiscussionComment {{ id body {AUTHOR} }} }} }}"""
Q_BIRTH_THREADS = "query BirthThreads($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { issues { totalCount } pullRequests { totalCount } } }"
Q_CATEGORIES = "query Categories($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { id discussionCategories(first: 25) { nodes { id name slug } } } }"
M_CREATE = f"""mutation CreateDiscussion($repo: ID!, $category: ID!, $title: String!, $body: String!) {{
  createDiscussion(input: {{repositoryId: $repo, categoryId: $category, title: $title, body: $body}}) {{ discussion {{ {DISCUSSION_FIELDS} }} }} }}"""
M_UPDATE = "mutation UpdateDiscussion($id: ID!, $body: String!) { updateDiscussion(input: {discussionId: $id, body: $body}) { discussion { id } } }"
M_CLOSE = "mutation CloseDiscussion($id: ID!) { closeDiscussion(input: {discussionId: $id}) { discussion { id } } }"
M_COMMENT = f"mutation AddDiscussionComment($id: ID!, $body: String!) {{ addDiscussionComment(input: {{discussionId: $id, body: $body}}) {{ comment {{ id body {AUTHOR} }} }} }}"
LAST = f"comments(last: 20) {{ nodes {{ id body {AUTHOR} }} }}"
Q_LAST_SAID = f"""query LastSaid($owner: String!, $name: String!, $number: Int!) {{ repository(owner: $owner, name: $name) {{
  issueOrPullRequest(number: $number) {{ ... on Issue {{ {LAST} }} ... on PullRequest {{ {LAST} }} }} }} }}"""
Q_LAST_TALKED = f"query LastTalked($owner: String!, $name: String!, $number: Int!) {{ repository(owner: $owner, name: $name) {{ discussion(number: $number) {{ {LAST} }} }} }}"
M_LOCK = "mutation LockLockable($id: ID!) { lockLockable(input: {lockableId: $id}) { lockedRecord { locked } } }"


class _SameHost(urllib.request.HTTPRedirectHandler):
    """The key is sent to the host it was made for and nowhere else: a redirect to another host is not followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            raise urllib.error.HTTPError(req.full_url, code, "redirect to another host refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Answered(PlatformError):
    """The host answered a GraphQL request, and the answer was an error: the host is there, the request is not liked."""

    gone = False

    def __init__(self, message: str):
        super().__init__(message, status=200, limited="rate limit" in message.lower())  # the host's own words, like any refusal of it


class GitHubPlatform(Platform):
    PAUSE = 1.0  # seconds of rest after every writing request: the host asks for at least one between them

    def __init__(self, root: Path, account: str, token: str, api: str = "https://api.github.com", owner_kind: str = "user", private: bool = False):
        """`account` owns the repositories: the authenticated user, or with `owner_kind` "org" an organisation.

        The world is public. `private` is for a rehearsal: every repository it creates is then private."""
        self.root, self.account, self.api, self.owner_kind, self.private = Path(root), account, api.rstrip("/"), owner_kind, private
        self._token = token
        self._opener = urllib.request.build_opener(_SameHost)
        self._basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        self._repos: dict | None = None
        self._cache: dict[str, dict[int, dict]] = {}
        self._ids: dict[tuple[str, int], str] = {}  # node ids of discussions
        self._categories: dict[str, tuple[str, str | None]] = {}
        self._pushed: dict[str, str] = {}
        self.threads_pending: dict[str, int] = {}
        self.discussion_ids: dict[str, str] = {}
        self.locks_pending: dict[str, dict] = {}
        self.categories_warned: list[str] = []
        self.notices: list[str] = []
        self.threads_missing: set[str] = set()  # remembered threads the host says it does not have, as this load saw it
        self.threads_found: set[str] = set()  # remembered threads read by themselves
        self.foreign_more: set[str] = set()
        self._comment_ids: dict[str, list[str]] | None = None
        self.comments_seen: dict[str, bool] = {}
        self.intend = self.said = lambda handle, digest: None  # the world's: an intent is saved before a word is written
        self.comments_single: set[str] = set()  # repositories whose request failed so often that it is split
        self.comments_alone: set[str] = set()  # ids the host refused even alone: asked alone, so the others load together
        self.comments_unknown: dict[str, int] = {}
        user = self._api("GET", "/user")
        self.me, self.login = str(user["id"]), user["login"]
        if owner_kind == "user" and self.login != account:  # letter by letter: the profile is found again by this very name
            raise PlatformError("the key belongs to another account than the one named")

    # ---------------------------------------------------------------- the wire

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "***").replace(self._basic, "***")

    def _call(self, method: str, url: str, body=None) -> tuple:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "eve",
                   "Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}  # fmt: skip
        request = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), headers, method=method)
        where = url.removeprefix(self.api)
        try:
            with self._opener.open(request, timeout=60) as response:
                data = response.read()
                return (json.loads(data) if data else None), response.headers.get("Link", "")
        except urllib.error.HTTPError as error:
            if error.code in (403, 429) and (error.headers.get("x-ratelimit-remaining") == "0" or error.headers.get("retry-after")):
                waits = (error.headers.get("x-ratelimit-reset", ""), error.headers.get("retry-after", ""))
                wait = next((v for v in waits if v.isascii() and v.isdecimal()), "the limit resets")
                raise PlatformError(self._scrub(f"{method} {where}: the API's rate limit is reached; try again after {wait}"), limited=True) from None
            try:
                message = json.loads(error.read()).get("message", "")
            except (ValueError, AttributeError):
                message = ""
            limited = error.code in (403, 429) and "rate limit" in str(message).lower()  # its second limit comes without the headers of the first
            raise PlatformError(self._scrub(f"{method} {where}: HTTP {error.code} {message}"), uncertain=error.code >= 500, status=error.code, limited=limited) from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise PlatformError(self._scrub(f"{method} {where}: {error}"), uncertain=True) from None
        finally:
            reading = method == "GET" or (where == "/graphql" and not str((body or {}).get("query", "")).lstrip().startswith("mutation"))
            if self.PAUSE and not reading:
                time.sleep(self.PAUSE)

    def _api(self, method: str, path: str, body=None):
        return self._call(method, self.api + path, body)[0]

    def _pages(self, path: str) -> list:
        out, url = [], self.api + path
        while url:
            data, link = self._call("GET", url)
            out += data
            url = next((part.split(";")[0].strip(" <>") for part in link.split(",") if 'rel="next"' in part), None)
            if url and not url.startswith(self.api + "/"):
                raise PlatformError("the API pointed to another host")
        return out

    def _graphql(self, query: str, **variables) -> dict:
        answer = self._api("POST", "/graphql", {"query": query, "variables": variables})
        if query == Q_COMMENT_NODES:
            nodes, errors = (answer.get("data") or {}).get("nodes"), answer.get("errors") or []
            missing = set()
            valid = isinstance(nodes, list) and len(nodes) == len(variables["ids"])
            for error in errors:
                path = error.get("path")
                if not (valid and error.get("type") == "NOT_FOUND" and isinstance(path, list) and len(path) == 2 and path[0] == "nodes"
                        and type(path[1]) is int and 0 <= path[1] < len(nodes) and nodes[path[1]] is None):
                    valid = False
                    break
                missing.add(path[1])
            if valid and missing == {i for i, node in enumerate(nodes) if node is None}:
                return answer["data"]
            raise _Answered(self._scrub(f"GraphQL: {errors[0].get('message', '') if errors else 'invalid comment nodes'}"))
        if answer.get("errors"):
            error = _Answered(self._scrub(f"GraphQL: {answer['errors'][0].get('message', '')}"))
            error.gone = all(e.get("type") == "NOT_FOUND" for e in answer["errors"])  # the host says: there is no such thing
            raise error
        return answer["data"]

    def _nodes(self, query: str, keys: list[str], after: str | None = None, **variables) -> list:
        out = []
        while True:
            data = self._graphql(query, after=after, **variables)
            for key in keys:
                data = data[key]
            out += data["nodes"]
            if not data["pageInfo"]["hasNextPage"]:
                return out
            after = data["pageInfo"]["endCursor"]

    def _git(self, *args: str) -> None:
        """git that talks to the remote: the key is in the environment only."""
        env = {"PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_TERMINAL_PROMPT": "0",
               "LC_ALL": "C", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraheader", "GIT_CONFIG_VALUE_0": f"Authorization: Basic {self._basic}"}  # fmt: skip
        run = subprocess.run(["git", *args], env=env, capture_output=True, text=True)
        if run.returncode:
            raise PlatformError(self._scrub(f"git {' '.join(args)}: {run.stderr.strip()}"), uncertain=True)

    def _name(self, repo: str) -> str:
        return self.account if repo == PROFILE else repo

    def _r(self, repo: str) -> str:
        return f"/repos/{self.account}/{self._name(repo)}"

    # ---------------------------------------------------------------- the block

    def _text(self, line: str, body: str, meta: dict) -> str:
        block = json.dumps(meta, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")
        return f"{line}\n\n{body}{MARK}{block}{END}"

    def _parse(self, by: str, text: str | None) -> tuple[str, dict] | None:
        head, mark, tail = (text or "").replace("\r\n", "\n").rpartition(MARK)
        if by != self.me or not mark or not tail.endswith(END):
            return None
        try:
            meta = json.loads(tail.removesuffix(END))
        except ValueError:
            return None
        return (head.partition("\n\n")[2], meta) if isinstance(meta, dict) else None

    def _thread_text(self, repo: str, meta: dict, body: str) -> str:
        return self._text(LINES.get(meta["kind"], "{author} writes").format(author=meta["author"], repo=repo), body, meta)

    def _thread(self, repo: str, number: int, kind: str, by, title: str, body: str | None, closed: bool) -> dict:
        by = str(by or "")
        data = {"repo": repo, "number": number, "kind": kind, "by": by, "author": "", "title": title, "body": (body or "").replace("\r\n", "\n"),
                "state": "closed" if closed else "open", "comments": [], "reactions": [], "reviews": []}  # fmt: skip
        parsed = self._parse(by, body)
        if parsed:
            data |= {"body": parsed[0], "title": parsed[1].pop("title", title)} | parsed[1]
        return data

    def _comment(self, thread: dict, by, text: str | None) -> None:
        by = str(by or "")
        parsed = self._parse(by, text)
        if not parsed or parsed[1].get("type") not in ("comments", "reactions", "reviews"):
            thread["comments"].append({"author": "", "body": (text or "").replace("\r\n", "\n"), "by": by})
            return
        body, meta = parsed
        key = meta.pop("type")
        thread[key].append(meta | ({} if key == "reactions" else {"body": body}) | {"by": by})

    def _rest(self, repo: str, item: dict, kind: str) -> dict:
        thread = self._thread(repo, item["number"], kind, (item.get("user") or {}).get("id"), item["title"], item["body"], item["state"] == "closed")
        self._count_comments(thread, item.get("comments", 0))
        return thread

    def _discussion(self, repo: str, node: dict) -> dict:
        number = DISCUSSION + node["number"]
        self._ids[(repo, number)] = node["id"]
        thread = self._thread(repo, number, "discussion", (node["author"] or {}).get("databaseId"), node["title"], node["body"], node["closed"])
        if "comments" in node:
            self._count_comments(thread, node["comments"]["totalCount"])
        return thread

    @property
    def comment_ids(self) -> dict[str, list[str]]:
        if self._comment_ids is None:
            file = self.path(PROFILE) / "ledger" / "comments.json"
            self._comment_ids = json.loads(file.read_text()) if file.exists() else {}
        return self._comment_ids

    def _count_comments(self, thread: dict, count: int) -> None:
        if thread["by"] == self.me and thread["author"]:
            handle = f"{thread['repo']}#{thread['number']}"
            self.comments_unknown[handle] = max(0, count - len(self.comment_ids.get(handle, [])))

    # ---------------------------------------------------------------- repositories

    def _all(self) -> dict:
        if self._repos is None:
            path = "/user/repos?affiliation=owner&per_page=100" if self.owner_kind == "user" else f"/orgs/{self.account}/repos?per_page=100"
            found = [r for r in self._pages(path) if r["name"] != PROFILE or r["name"] == self.account]  # never two called profile
            self._repos = {PROFILE if r["name"] == self.account else r["name"]: r for r in found}
        return self._repos

    def _find(self, repo: str) -> dict | None:
        """One repository asked of the host by its name. The list is no witness: it may lag behind or leave out what is there."""
        if repo not in self._all():
            try:
                info = self._api("GET", self._r(repo))
            except PlatformError as error:
                if error.status != 404:  # only a clear no means that it is not there
                    raise
                return None
            if info.get("name") != self._name(repo) or (info.get("owner") or {}).get("login", "").lower() != self.account.lower():
                return None  # the host led on to another repository: not the one asked for
            self._all()[repo] = info
        return self._all()[repo]

    def holds(self, repo: str, file: str) -> bool:
        """Whether the host itself has this file in the repository, whatever a list or a copy on this disk says."""
        try:
            self._api("GET", f"{self._r(repo)}/contents/{file}")
        except PlatformError as error:
            if error.status != 404:
                raise
            return False
        return True

    def unknown(self, repos) -> list[str]:
        """Those of the named repositories that the host does not have, each asked by its name."""
        return [repo for repo in repos if not self._find(repo)]

    def refresh(self) -> None:
        """Forget what was read; the next call reads the platform again."""
        self._repos, self._cache = None, {}
        self._categories.clear()
        self.threads_missing.clear()
        self.threads_found.clear()
        self.foreign_more.clear()
        self.comments_seen.clear()
        self.comments_unknown.clear()

    def path(self, repo: str) -> Path:
        """The working copy; a repository that exists only on the platform is cloned first."""
        path = self.root / "repos" / repo
        if not path.exists() and self._find(repo):
            path.parent.mkdir(parents=True, exist_ok=True)
            self._git("clone", "-q", self._all()[repo]["clone_url"], str(path))
        return path

    def _open(self, repo: str) -> None:
        if self.repository(repo)["archived"]:
            raise PlatformError(f"{repo} is archived and read-only")

    def create_repository(self, repo: str, description: str) -> None:
        doors = repo in (PROFILE, UNIVERSE)
        path, settings = self.root / "repos" / repo, {"description": description, "has_issues": doors, "has_discussions": doors, "has_wiki": False, "has_projects": False}
        if self._find(repo):  # the two the world begins with may be there before it: adopted as they are
            if repo not in (PROFILE, UNIVERSE):
                if path.exists() or repo not in getattr(self, "births_pending", {}):  # one that lives here already is never taken over
                    raise PlatformError(f"{repo} exists")
                info = self._api("GET", self._r(repo))
                owner = info.get("owner") or {}
                if info.get("name") != repo or owner.get("login", "").lower() != self.account.lower() or info.get("fork") or info.get("archived"):
                    raise PlatformError(f"{repo} exists")
                if self.owner_kind == "user" and str(owner.get("id")) != self.me:
                    raise PlatformError(f"{repo} exists")
                if info.get("has_issues") is not False or info.get("has_discussions") is not False:
                    raise PlatformError(f"{repo} exists")
                if self._pages(self._r(repo) + "/issues?state=all&per_page=100") or self._nodes(
                    Q_DISCUSSIONS, ["repository", "discussions"], owner=self.account, name=self._name(repo)
                ):
                    raise PlatformError(f"{repo} exists")
                counts = self._graphql(Q_BIRTH_THREADS, owner=self.account, name=self._name(repo))["repository"]
                if counts["issues"]["totalCount"] != 0 or counts["pullRequests"]["totalCount"] != 0:
                    raise PlatformError(f"{repo} exists")
                # Only the exact first commit computed by the world may stand behind the shut doors.
                expected = self.births_pending[repo].get("sha")
                self.root.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                    self._git("clone", "-q", "--mirror", info["clone_url"], tmp)
                    refs = dict(line.split() for line in gitutil.git(Path(tmp), "for-each-ref", "--format=%(refname) %(objectname)").splitlines())
                    if refs and (not expected or refs.get("refs/heads/main") != expected or any(
                        ref not in ("refs/heads/main", "refs/tags/born") or sha != expected for ref, sha in refs.items()
                    )):
                        raise PlatformError(f"{repo} exists")
                gitutil.init(path)
                gitutil.git(path, "remote", "add", "origin", info["clone_url"])
                self._all()[repo] = info
            else:
                self._all()[repo] |= self._api("PATCH", self._r(repo), settings)
            if not (self.path(repo) / ".git").exists():
                raise PlatformError(f"{repo} has no working copy")
            return
        if path.exists():
            raise PlatformError(f"{repo} exists")
        where = "/user/repos" if self.owner_kind == "user" else f"/orgs/{self.account}/repos"
        try:
            made = self._api("POST", where, {"name": self._name(repo), "private": self.private, "auto_init": False} | settings)
        except PlatformError as error:
            if error.uncertain:
                self._repos = None  # the host may now have a repository that this process has not seen
            raise
        gitutil.init(path)
        gitutil.git(path, "remote", "add", "origin", made["clone_url"])
        self._all()[repo] = made
        self._cache[repo] = {}

    def open_birth(self, repo: str) -> None:
        self._all()[repo] |= self._api("PATCH", self._r(repo), {"has_issues": True, "has_discussions": True})
        self._categories.pop(repo, None)

    def archive_repository(self, repo: str, archived: bool = True) -> None:
        if archived:
            self.sync(repo)  # an archived repository takes no push: what it has, it gets now
        self._all()[repo] |= self._api("PATCH", self._r(repo), {"archived": archived})

    def repository(self, repo: str) -> dict:
        info = self._find(repo) or self._all()[repo]  # asked by its name when the list does not show it
        return {"description": info.get("description") or "", "topics": list(info.get("topics") or []), "archived": bool(info.get("archived"))}

    def set_about(self, repo: str, description: str, topics: list[str]) -> None:
        self._open(repo)
        self._all()[repo] |= self._api("PATCH", self._r(repo), {"description": description})
        self._all()[repo]["topics"] = self._api("PUT", self._r(repo) + "/topics", {"names": topics})["names"]

    # ---------------------------------------------------------------- threads

    def _load_issues(self, repo: str, threads: dict) -> None:
        login = urllib.parse.quote(self.login, safe="")
        for item in self._pages(f"{self._r(repo)}/issues?state=all&creator={login}&per_page=100"):
            if str((item.get("user") or {}).get("id")) == self.me:
                threads[item["number"]] = self._rest(repo, item, "pull" if "pull_request" in item else "issue")
                self.threads_pending.pop(f"{repo}#{item['number']}", None)
        for handle in list(self.threads_pending):
            place, number = handle.split("#")
            if place != repo or int(number) >= DISCUSSION:
                continue
            try:
                item = self._api("GET", f"{self._r(repo)}/issues/{number}")
            except PlatformError as error:
                if error.status not in (404, 410):
                    raise  # no answer is not an absence: the load ends as when a list fails
                item = None
            if item and str((item.get("user") or {}).get("id")) == self.me:
                threads[item["number"]] = self._rest(repo, item, "pull" if "pull_request" in item else "issue")
                self.threads_found.add(handle)
            else:
                self.threads_missing.add(handle)

    def _load_foreign(self, repo: str, threads: dict) -> None:
        url = f"{self.api}{self._r(repo)}/issues?state=open&sort=created&direction=asc&per_page=100"
        pages = own = 0
        while url:
            items, link = self._call("GET", url)
            pages += 1
            for item in items:
                if str((item.get("user") or {}).get("id")) != self.me:
                    threads[item["number"]] = self._rest(repo, item, "pull" if "pull_request" in item else "issue") | {"created_at": item["created_at"]}
                else:
                    own += 1  # the world's own open threads never close by themselves: they must not use up the bound
                    if item["number"] not in threads:  # this list shows what the first did not yet and the single read missed
                        threads[item["number"]] = self._rest(repo, item, "pull" if "pull_request" in item else "issue")
                    self.threads_missing.discard(f"{repo}#{item['number']}")
                    self.threads_pending.pop(f"{repo}#{item['number']}", None)
            url = next((part.split(";")[0].strip(" <>") for part in link.split(",") if 'rel="next"' in part), None)
            if url and not url.startswith(self.api + "/"):
                raise PlatformError("the API pointed to another host")
            if url and pages >= 2 + own // 100:
                self.foreign_more.add(repo)
                return

    def _load_comments(self, repo: str, threads: dict) -> None:
        remembered = [(int(handle.split("#")[1]), id_) for handle, ids in self.comment_ids.items() if handle.startswith(repo + "#") for id_ in ids]
        together = [id_ for _, id_ in remembered if id_ not in self.comments_alone]
        found = {id_: self._alone(id_) for _, id_ in remembered if id_ in self.comments_alone}
        for start in range(0, len(together), 100):
            batch = together[start : start + 100]
            try:
                found |= dict(zip(batch, self._graphql(Q_COMMENT_NODES, ids=batch)["nodes"], strict=True))
            except _Answered:
                if repo not in self.comments_single:
                    raise
                single = {id_: self._alone(id_) for id_ in batch}
                if len(batch) > 1 and all(node is False for node in single.values()):
                    raise  # the host likes none of them: that is not one bad id
                found |= single
        refused = {id_ for id_, node in found.items() if node is False}
        self.comments_alone = self.comments_alone - set(found) | refused
        for number, id_ in remembered:
            node = found[id_]
            by = str((node.get("author") or {}).get("databaseId")) if node else ""
            self.comments_seen[id_] = by == self.me
            if by == self.me and number in threads:
                self._comment(threads[number], by, node["body"])

    def _alone(self, id_: str) -> dict | None | bool:
        """One remembered comment asked for by itself: False when the host answers with an error for it alone."""
        try:
            return self._graphql(Q_COMMENT_NODES, ids=[id_])["nodes"][0]
        except _Answered:
            return False

    def _load_discussions(self, repo: str, threads: dict) -> None:
        _, category = self._category(repo)  # a failure ends the load like that of any list: the world's own threads are never cut out
        if category:
            for node in self._nodes(Q_LOAD_DISCUSSIONS, ["repository", "discussions"], owner=self.account, name=self._name(repo), category=category):
                if str((node["author"] or {}).get("databaseId")) == self.me:
                    number = DISCUSSION + node["number"]
                    threads[number] = self._discussion(repo, node)
                    self.threads_pending.pop(f"{repo}#{number}", None)
        for handle in list(self.threads_pending):
            place, number = handle.split("#")
            if place != repo or int(number) < DISCUSSION:
                continue
            try:
                node = self._graphql(Q_DISCUSSION, id=self.discussion_ids[handle])["node"]
            except _Answered as error:
                if not error.gone:
                    raise
                node = None
            if node and DISCUSSION + node["number"] == int(number) and str((node["author"] or {}).get("databaseId")) == self.me:
                threads[int(number)] = self._discussion(repo, node)
                self.threads_found.add(handle)
            else:
                self.threads_missing.add(handle)
        pages, own, after = 0, 0, None
        while True:  # one page, and as many more as the world's own open conversations fill
            found = self._graphql(Q_OPEN_DISCUSSIONS, owner=self.account, name=self._name(repo), after=after)["repository"]["discussions"]
            pages += 1
            for node in found["nodes"]:
                if str((node["author"] or {}).get("databaseId")) != self.me:
                    threads[DISCUSSION + node["number"]] = self._discussion(repo, node)
                else:
                    own += 1
            if not found["pageInfo"]["hasNextPage"]:
                return
            if pages >= 1 + own // 100:
                self.foreign_more.add(repo)
                return
            after = found["pageInfo"]["endCursor"]

    def _category(self, repo: str) -> tuple[str, str | None]:
        if repo not in self._categories:
            found = self._graphql(Q_CATEGORIES, owner=self.account, name=self._name(repo))["repository"]
            categories = found["discussionCategories"]["nodes"]
            chosen = next((c for c in categories if c["slug"] == "announcements"), None)  # no other will do: anyone may open one elsewhere
            if chosen is None and categories and repo not in self.categories_warned:
                self.categories_warned.append(repo)
                self.notices.append(f"{repo} has no announcements category: no conversation can be opened there")
            self._categories[repo] = (found["id"], chosen["id"] if chosen else None)
        return self._categories[repo]

    def lock_thread(self, repo: str, number: int) -> None:
        if number >= DISCUSSION:
            self._graphql(M_LOCK, id=self.discussion_ids[f"{repo}#{number}"])
        else:
            self._api("PUT", f"{self._r(repo)}/issues/{number}/lock")

    def limit_interactions(self, repo: str) -> None:
        if self.private:
            return
        path = self._r(repo) + "/interaction-limits"
        self._api("PUT", path, {"limit": "collaborators_only", "expiry": "one_week"})
        answer = self._api("GET", path)
        if not answer or answer.get("limit") != "collaborators_only":
            raise PlatformError("the interaction limit did not hold")

    def _load(self, repo: str) -> dict[int, dict]:
        if repo not in self._cache:
            threads = {}
            self._load_issues(repo, threads)
            self._load_foreign(repo, threads)
            self._load_discussions(repo, threads)
            try:
                self._load_comments(repo, threads)
            except PlatformError as error:  # nothing is kept: a world without its own words must not be played
                raise Unread(repo) from error
            self._cache[repo] = threads
        return self._cache[repo]

    def open_thread(self, repo: str, kind: str, author: str, title: str, body: str, **extra) -> int:
        self._open(repo)
        threads, r = self._load(repo), self._r(repo)
        meta = {"kind": kind, "author": author, "state": "open"} | extra | ({} if title else {"title": ""})
        text = self._thread_text(repo, meta, body)
        title = title or text.partition("\n")[0]
        if kind == "pull":
            self._git("-C", str(self.path(repo)), "push", "-q", "origin", f"refs/heads/{extra['branch']}")
            thread = self._rest(repo, self._api("POST", f"{r}/pulls", {"title": title, "head": extra["branch"], "base": "main", "body": text}), "pull")
        elif kind == "discussion":
            repo_id, category = self._category(repo)
            if category is None:
                raise PlatformError(f"{repo} has no place for a conversation")
            node = self._graphql(M_CREATE, repo=repo_id, category=category, title=title, body=text)["createDiscussion"]["discussion"]
            thread = self._discussion(repo, node)
        else:
            labels = list(dict.fromkeys([kind, *extra.get("labels", [])]))
            thread = self._rest(repo, self._api("POST", f"{r}/issues", {"title": title, "body": text, "labels": labels}), "issue")
        threads[thread["number"]] = thread
        handle, opened = f"{repo}#{thread['number']}", extra.get("opened", 0)
        self.threads_pending[handle] = opened
        if kind == "discussion":
            self.discussion_ids[handle] = self._ids[(repo, thread["number"])]
        try:
            self.lock_thread(repo, thread["number"])
        except PlatformError:
            self.locks_pending[handle] = {"opened": opened, "last": opened}
            self.notices.append(f"the thread could not be locked: {handle}")
        return thread["number"]

    def thread(self, repo: str, number: int) -> dict | None:
        if repo not in self._all():
            return None
        return copy.deepcopy(self._load(repo).get(number))

    def threads(self) -> list[dict]:
        out = [t for repo in self._all() for t in self._load(repo).values()]
        return copy.deepcopy(sorted(out, key=lambda t: (t.get("opened", 0), t["repo"], t["number"])))

    def _say(self, repo: str, number: int, key: str, line: str, body: str, meta: dict) -> None:
        self._open(repo)
        thread = self._load(repo)[number]
        text = self._text(line, body, meta | {"type": key})
        handle, digest = f"{repo}#{number}", self._digest(text)
        self.intend(handle, digest)  # a run that dies after the host took the word must find it again
        if thread["kind"] == "discussion":
            made = self._graphql(M_COMMENT, id=self._ids[(repo, number)], body=text)["addDiscussionComment"]["comment"]
            self.comment_ids.setdefault(handle, []).append(made["id"])
            self._comment(thread, (made["author"] or {}).get("databaseId"), made["body"])
        else:
            made = self._api("POST", f"{self._r(repo)}/issues/{number}/comments", {"body": text})
            self.comment_ids.setdefault(handle, []).append(made["node_id"])
            self._comment(thread, made["user"]["id"], made["body"])
        self.said(handle, digest)

    @staticmethod
    def _digest(text: str) -> str:
        return hashlib.sha256(text.replace("\r\n", "\n").strip().encode()).hexdigest()

    def find_said(self, repo: str, number: int, digest: str) -> bool:
        """Whether a word the world meant to write stands among the last of its thread; if so its id is remembered. Read by this one bound request only."""
        handle, names = f"{repo}#{number}", {"owner": self.account, "name": self._name(repo)}
        if number >= DISCUSSION:
            found = self._graphql(Q_LAST_TALKED, number=number - DISCUSSION, **names)["repository"]["discussion"]
        else:
            found = self._graphql(Q_LAST_SAID, number=number, **names)["repository"]["issueOrPullRequest"]
        known = self.comment_ids.get(handle, [])
        for node in ((found or {}).get("comments") or {}).get("nodes") or []:
            if str((node.get("author") or {}).get("databaseId")) == self.me and node["id"] not in known and self._digest(node["body"] or "") == digest:
                self.comment_ids.setdefault(handle, []).append(node["id"])
                self._cache.pop(repo, None)  # what was read of this repository before does not hold the word
                return True
        return False

    def comment(self, repo: str, number: int, author: str, body: str) -> None:
        self._say(repo, number, "comments", f"{author} says", body, {"author": author})

    def react(self, repo: str, number: int, author: str, emoji: str) -> None:
        self._say(repo, number, "reactions", f"{author} answers with {emoji}", "", {"author": author, "emoji": emoji})

    def review(self, repo: str, number: int, author: str, verdict: str, body: str) -> None:
        self._say(repo, number, "reviews", f"{author} decides: {verdict}", body, {"author": author, "verdict": verdict})

    def close_thread(self, repo: str, number: int, state: str) -> None:
        """Close it and note the engine's word. "merged" only notes it: the push of main merges it on GitHub."""
        thread = self._load(repo).get(number)
        if thread is None:
            raise PlatformError(f"{repo}#{number} could not be read")
        archived = self.repository(repo)["archived"]
        if archived:  # even a dead being's wish must be able to end
            self.archive_repository(repo, False)
        ours = thread["by"] == self.me and thread["author"]
        text = self._thread_text(repo, {k: v for k, v in thread.items() if k not in PLAIN} | {"state": state} | ({} if thread["title"] else {"title": ""}),
                                 thread["body"]) if ours else None  # fmt: skip
        shut = state != "merged"
        if thread["kind"] == "discussion":
            if text:
                self._graphql(M_UPDATE, id=self._ids[(repo, number)], body=text)
            if shut:
                self._graphql(M_CLOSE, id=self._ids[(repo, number)])
        else:
            change = ({"body": text} if text else {}) | ({"state": "closed"} if shut else {})
            self._api("PATCH", f"{self._r(repo)}/{'pulls' if thread['kind'] == 'pull' else 'issues'}/{number}", change)
        thread["state"] = state if ours else "closed"
        if archived:
            self.archive_repository(repo, True)

    def merge_pull(self, repo: str, number: int, when: int) -> bool:
        self._open(repo)
        pull, path = self.thread(repo, number), self.path(repo)
        branch = pull["branch"] if gitutil.head(path, f"refs/heads/{pull['branch']}") else f"origin/{pull['branch']}"  # a fresh clone
        if "head" in pull and (gitutil.head(path, branch) != pull["head"] or gitutil.head(path, f"{pull['head']}^{{commit}}") != pull["head"]):
            return False
        try:
            gitutil.git(path, "merge", "-q", "--no-ff", "-m", f"merge pull request {number}", pull.get("head", branch), when=when)
        except gitutil.GitError:
            gitutil.git(path, "merge", "--abort", check=False)
            return False
        return True

    # ---------------------------------------------------------------- releases, pages, push

    def create_release(self, repo: str, author: str, title: str, body: str) -> str:
        self._open(repo)
        path = self.path(repo)
        tag = f"v{sum(1 for t in gitutil.git(path, 'tag', '-l', 'v*').split() if t[1:].isdigit()) + 1}"
        gitutil.git(path, "tag", tag)
        self._git("-C", str(path), "push", "-q", "origin", f"refs/tags/{tag}")
        self._api("POST", self._r(repo) + "/releases", {"tag_name": tag, "name": title, "body": self._text(f"{author} closes a chapter", body, {"author": author})})
        return tag

    def publish_page(self, repo: str, text: str) -> None:
        """`index.md` alone on the branch `pages`, served by Pages."""
        self._open(repo)
        path = self.path(repo)
        with tempfile.TemporaryDirectory() as tmp:
            page, tree = Path(tmp) / "page", Path(tmp) / "tree"
            page.write_text(text + "\n")
            blob = gitutil.git(path, "hash-object", "-w", str(page))
            tree.write_bytes(b"100644 index.md\0" + bytes.fromhex(blob))
            tree_sha = gitutil.git(path, "hash-object", "-t", "tree", "-w", str(tree))
        parent = gitutil.head(path, "refs/heads/pages") or gitutil.head(path, "refs/remotes/origin/pages")  # or a fresh clone's
        when = int(gitutil.git(path, "log", "-1", "--format=%ct", "main"))  # the time of the world, not of the machine
        sha = gitutil.git(path, "commit-tree", tree_sha, *(["-p", parent] if parent else []), "-m", "page", when=when)
        gitutil.git(path, "update-ref", "refs/heads/pages", sha)
        self._git("-C", str(path), "push", "-q", "origin", "refs/heads/pages")
        info = self._find(repo) or self._all()[repo]
        if not info.get("has_pages"):
            self._api("POST", self._r(repo) + "/pages", {"source": {"branch": "pages", "path": "/"}})
            info["has_pages"] = True

    def sync(self, repo: str) -> None:
        """Push main and all tags, when they changed since the last push of this process."""
        path = self.path(repo)
        refs = gitutil.git(path, "for-each-ref", "refs/heads/main", "refs/tags")
        if not refs or self._pushed.get(repo) == refs or self.repository(repo)["archived"]:
            return
        self._git("-C", str(path), "push", "-q", *(["--atomic"] if repo in getattr(self, "births_pending", {}) else []), "origin", "refs/heads/main", "--tags")
        self._pushed[repo] = refs

    def snapshot(self, target: Path) -> None:
        for repo in self._all():
            copy_ = target / "repos" / repo
            shutil.copytree(self.path(repo), copy_, symlinks=True)
            for branch in gitutil.git(copy_, "for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin").split():
                gitutil.git(copy_, "branch", "-q", branch, f"origin/{branch}", check=False)  # what only the remote had stays
            gitutil.git(copy_, "remote", "remove", "origin", check=False)
            meta = target / "platform" / repo
            files = {"repo.json": self.repository(repo)} | {f"threads/{t['number']}.json": t for t in self._load(repo).values()}
            for item in self._pages(f"{self._r(repo)}/releases?per_page=100"):
                by = str((item.get("author") or {}).get("id") or "")
                body, said = self._parse(by, item["body"]) or (item["body"] or "", {})
                files[f"releases/{item['tag_name']}.json"] = {"by": by, "author": said.get("author", ""), "title": item["name"] or "", "body": body}
            for name, data in files.items():
                (meta / name).parent.mkdir(parents=True, exist_ok=True)
                (meta / name).write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
