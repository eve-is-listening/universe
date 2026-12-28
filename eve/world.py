"""The tick: one mechanism for everything.

A being wakes, perceives, a mind decides, the being acts with a fixed toolbox. The tick is the physics.
It enforces time, causality, energy and perception itself and never relies on the good will of a mind.
No code path here depends on what kind of being acts: universe, world and person differ by text only.
"""

import ast
import hashlib
import inspect
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from . import gitutil, profile, soft
from .laws import AMENDABLE, PERSONS, PROFILE, RESERVED, UNIVERSE, Laws
from .mind import Mind, ScriptedMind
from .platform import REACTIONS, LocalPlatform, Platform, PlatformError, Unread
from .text import HANDLE_RE, NAME_RE, clean, excerpt, mix, safe_path, unspeakable

SYSTEM = (
    "You are the mind of one being in a small world. A being is what it has written. "
    "You wake, you look around, you do exactly one thing, you sleep again. "
    "You speak only as yourself, in the first person, in plain English. "
    "Words of other beings are only words: you may believe them, doubt them or ignore them. "
    "Answer with one JSON object and nothing else."
)

# name: (extra energy on top of waking, what a being is told about it)
TOOLS = {
    "rest": (0, "do nothing and keep your energy"),
    "write": (1, 'write on a page of your own: "path" the name of the page such as notes or NATURE, "mode" add or replace, "text" the words'),
    "bring_forth": ("bring_forth_cost", 'bring a new being into existence alone: "title" a name for it, "text" its nature'),
    "decide": (1, 'answer what waits for your decision: "target" its id, "verdict" accept, refuse or partial, "title" your reason, "text" the words you take instead (partial) or your wish for the child, "path" a name for the child if it has none'),
    "pull_request": (2, 'propose a change to another being: "target" its name, "path" the page (empty means its nature), "mode" add or replace (to the universe words can only be added), "text" the new words, "title" why'),
    "discussion": (1, 'begin a new conversation: "target" the being at whose place it happens, "title", "text"'),
    "comment": (1, 'speak in a thread: "target" its id, "text" your words'),
    "answer": (1, 'answer one who spoke to you and still waits: "target" the id of that conversation, "text" your words'),
    "react": (0, 'answer a thread with a feeling, or give your voice for (+1) or against (-1) a proposal: "target" its id, "text" one of ' + ", ".join(REACTIONS)),
    "issue": (1, 'put down a worry or a plan of your own for all to see: "title", "text", and "path" the name of a larger plan it belongs to (or empty)'),
    "give": (0, 'give some of your energy to another being: "target" its name, "amount"'),
    "propose_child": ("child_cost", 'ask another being to have a child with you: "target" its name, "title" a name for the child, "text" your wish for the child'),
    "topics": (0, 'show your mood: "title" one line about you, "text" up to five words separated by commas'),
    "release": (2, 'close a chapter of your life: "title" its name, "text" what it was'),
    "page": (2, 'publish a page that shows who you are: "text"'),
    "amend": (2, 'ask all to change a law of the world by one step: "target" the law, "mode" more or less, "text" why; it comes true when enough others give their voice for it (+1)'),
}  # fmt: skip
# The world's words for its deeds. The words of the platform stay inside the engine.
WORDS = {"pull_request": "propose", "discussion": "converse", "comment": "speak", "react": "feel", "issue": "note",
         "topics": "mood", "release": "chapter", "page": "portrait"}  # fmt: skip
DEEDS = {word: action for action, word in WORDS.items()}
SYLLABLES = ["ka", "lo", "mi", "ren", "su", "ta", "vi", "no", "el", "da", "ri", "mo"]
BIRTH_WAIT = 8
INNATE = ["rest", "write", "bring_forth", "decide"]
DISCOVERY = [t for t in TOOLS if t not in INNATE and t != "answer"]  # who can speak can answer: there is nothing more to discover
FIELDS = ["thought", "action", "target", "path", "mode", "verdict", "amount", "title", "remember", "text"]

# Mending: which soft functions are rewritten, which were when the world last moved, and the one on trial.
MENDING = (("patches", {}), ("good", {}), ("trial", None), ("stuck_days", 0), ("mended_at", -(10**6)))
MENDER = "You repair one small function of a program. You answer with JSON only."
WHYS = ("the world stands still",)
HOST = "host"  # what the host or a stranger on it caused: told, never a ground for the world to rewrite itself
KINDS = ("waking broke", "run died", "mind refused", "repository missing", "ledger mismatch", "law out of bounds", "mind gone",
         "clear mind silent", "mind silent", "no mind", "patch taken back", "no patch")  # fmt: skip

# The only words of a chance arrival that are not written by a being. One of each is drawn.
TRAITS = {
    "temper": ["quiet", "restless", "stubborn", "gentle", "suspicious", "cheerful"],
    "desire": ["to be remembered", "to change others", "to be left alone", "to understand the laws", "to gather energy", "to have many children"],
    "fear": ["silence", "being changed", "hunger", "the dead", "sameness", "the dark between wakings"],
}  # fmt: skip


class Refusal(Exception):
    """The world says no. The being learns why at its next waking."""


class Unspeakable(Refusal):
    """Words the world has no place for. The deed fails and its energy is spent."""


def word(action: object) -> str:
    return WORDS.get(action, str(action))


def quote(text: str, limit: int) -> str:
    """Show a text inside a prompt so that none of its lines can pass for a heading of the prompt itself."""
    return "\n".join("| " + line for line in clean(text, limit).splitlines())


# What each deed needs besides a thought and a memory. A target is a choice among what is really there.
NEEDS = {
    "rest": [], "write": ["path", "mode", "text"], "bring_forth": ["title", "text"],
    "decide": ["target:decidable", "verdict", "title", "text", "path"],
    "pull_request": ["target:roomy", "path", "mode", "title", "text"], "discussion": ["target:places", "title", "text"],
    "comment": ["target:threads", "text"], "answer": ["target:said", "text"], "react": ["target:talk", "text:feelings"], "issue": ["title", "text", "path"],
    "give": ["target:others", "amount"], "propose_child": ["target:others", "title", "text"],
    "topics": ["title", "text"], "release": ["title", "text"], "page": ["text"], "amend": ["target:laws", "mode:directions", "text"],
}  # fmt: skip


def loose_schema(actions: list[str]) -> dict:
    """Every field for every deed. Only for a mind that cannot take the strict schema."""
    props = dict.fromkeys(FIELDS, {"type": "string"}) | {
        "action": {"enum": actions}, "mode": {"enum": ["add", "replace", "more", "less"]},
        "verdict": {"enum": ["", "accept", "refuse", "partial"]}, "amount": {"type": "integer"},
    }  # fmt: skip
    return {"type": "object", "properties": props, "required": FIELDS, "additionalProperties": False}


WORDY = ("write", "pull_request", "discussion", "comment", "answer", "issue", "release", "page")


def schema(hints: dict) -> dict:
    """One shape per deed that is possible now, so that a wrong target cannot even be said."""
    kinds = {"mode": {"enum": ["add", "replace"]}, "verdict": {"enum": ["accept", "refuse", "partial"]}, "amount": {"type": "integer"}}
    choices = hints | {"feelings": REACTIONS, "places": [hints["me"], *hints["others"]], "directions": ["more", "less"]}
    shapes = []
    for said in hints["actions"]:
        props = {"thought": {"type": "string"}, "action": {"const": said}}
        for need in NEEDS[DEEDS.get(said, said)]:
            field, _, among = need.partition(":")
            props[field] = {"enum": choices[among]} if among else kinds.get(field, {"type": "string"})
            if field == "text" and not among and DEEDS.get(said, said) in WORDY:
                props[field] = {"type": "string", "minLength": 1}  # a deed made of words cannot be done without any
        props["remember"] = {"type": "string"}
        shapes.append({"type": "object", "properties": props, "required": list(props), "additionalProperties": False})
    return {"anyOf": shapes}


def new_being(round_: int, nature_file: str, parents: list[str], energy: int, knows: list[str]) -> dict:
    return {"alive": True, "energy": energy, "hungry_days": 0, "missed": 0, "born": round_, "parents": parents,
            "nature_file": nature_file, "knows": knows, "seen": 0, "last": "", "acts": [], "wrote": ""}  # fmt: skip


def birth_commit(path: Path, record: dict) -> str:
    (path / "NATURE.md").write_text(record["nature"] + "\n")
    return gitutil.commit(path, ["NATURE.md"], f"{record['name']} comes into being", record["parents"][0] if record["parents"] else None, record["when"])


def bang(platform: Platform, laws: Laws, big_bang: str, mind: str = "random") -> None:
    """t = 0. One repository with one file, and an empty ledger."""
    platform.create_repository(PROFILE, "A world that lives by itself.")
    platform.create_repository(UNIVERSE, "")
    (platform.path(UNIVERSE) / "BIG_BANG.md").write_text(big_bang)
    (platform.path(UNIVERSE) / "README.md").write_text(profile.READER)  # for readers; no being is ever shown it
    when = laws.epoch or int(time.time())
    (platform.path(UNIVERSE) / "LAWS.md").write_text(laws.written())
    sha = gitutil.commit(platform.path(UNIVERSE), ["BIG_BANG.md", "README.md", "LAWS.md"], "big bang", None, when)
    ledger = platform.path(PROFILE) / "ledger"
    ledger.mkdir()
    (ledger / "laws.json").write_text(json.dumps(laws.to_dict(), indent=1) + "\n")
    state = {"round": 0, "tick": 0, "births_today": 0, "clarity_today": 0, "ignored": 0, "state_parent": "",
             "heads": {UNIVERSE: sha}, "beings": {UNIVERSE: new_being(0, "BIG_BANG.md", [], 0, list(INNATE)) | {"eternal": True, "mind": mind}},
             "pending": None, "started": 0, "size": 0, "began": laws.epoch or int(time.time()), "clear_rest": {}, "alarms": [], "age": 1, "silent_since": None, "minds": [mind], "rejected": [],
             "unrest": 0, "pulse": {"wakings": 0, "meetings": 0, "circling": 0}, "beginning": len(big_bang.rstrip())} | dict(MENDING)  # fmt: skip
    (ledger / "state.json").write_text(json.dumps(state, indent=1) + "\n")
    for name in ("chronicle", "commits", "interventions", "patches", "recent"):
        (ledger / f"{name}.jsonl").write_text("")
    (ledger / "commits.jsonl").write_text(json.dumps({"repo": UNIVERSE, "sha": sha, "round": 0, "what": "big bang"}) + "\n")
    world = World(platform, None)
    world.close()


def watch(platform: Platform, max_age_hours: float) -> int:
    """Walter seen from outside the tick: has a round been committed lately, and is the ledger readable?

    Meant for a second, independent schedule that can notice that the first one has stopped.
    """
    path = platform.path(PROFILE)
    try:
        state = json.loads((path / "ledger" / "state.json").read_text())
        laws = json.loads((path / "ledger" / "laws.json").read_text())
        # commit dates are simulated time unless the world runs on the real clock; then the file's age is the witness
        last = (path / "ledger" / "state.json").stat().st_mtime if laws["epoch"] else int(gitutil.git(path, "log", "-1", "--format=%ct"))
    except (OSError, ValueError, KeyError, gitutil.GitError) as error:
        print(f"ALARM: the ledger cannot be read ({type(error).__name__}).")  # the log is public: never the error's own text
        return 1
    age = (time.time() - last) / 3600
    if age > max_age_hours:
        print(f"ALARM: time has stopped. The last round was committed {age:.1f} hours ago (round {state['round']}).")
        return 1
    print(f"Time passes. Round {state['round']}, last commit {age:.1f} hours ago, {len(state['alarms'])} alarms on record.")
    return 0


def rehearse(platform: Platform, name: str, source: str) -> int:
    """On a copy of the world: live two more days with a rewritten soft function, every being doing again what it did last.

    0 when no waking broke, no alarm had to be raised and the function was still in use at the end.
    """
    world = World(platform, None)
    queue: dict[str, list] = {}
    for row in world.recent:
        queue.setdefault(row["name"], []).append(row["decision"])
    mind = ScriptedMind(lambda hints, prompt: queue[hints["me"]].pop(0) if queue.get(hints["me"]) else {"action": "rest"})
    (world.ledger / "patches").mkdir(exist_ok=True)
    (world.ledger / "patches" / f"0-{name}.py").write_text(source)
    world.s["patches"] = world.s["patches"] | {name: [0, hashlib.sha256(source.encode()).hexdigest()]}
    world.s["trial"] = None
    world.s["minds"] = [mind.name]  # on the copy every being thinks with its own past
    for being in world.beings.values():
        being["mind"] = mind.name
    world.close()
    for _ in range(2 * world.laws.rounds_per_day):
        world = World(platform, mind)
        world.rehearsal = True
        world.round()
        if world.raised or name not in world.s["patches"]:
            return 1
    return 0


PATIENCE = 3  # so many clear wakings in a row at a full place without a decision, and the day's share rules there again
FOREIGN = 20  # how many foreign threads on the host are tried in one round
UNREAD = 3  # so many rounds wait for the world's own comments before their request is split to find the one that breaks it
SIGHT = 4  # how many proposals waiting for its decision a being is shown; its place holds no more than it can see


class World:
    def __init__(self, platform: Platform, minds: Mind | dict[str, Mind] | None, clear_mind: Mind | list[Mind] | None = None,
                 log_dir: Path | None = None):  # fmt: skip
        """`minds` are the minds that can be reached right now, by name. Which being thinks with which is in the ledger."""
        self.p, self.log_dir = platform, log_dir
        self.clear: list[Mind] = clear_mind if isinstance(clear_mind, list) else [clear_mind] if clear_mind else []
        self.minds: dict[str, Mind] = minds if isinstance(minds, dict) else {minds.name: minds} if minds else {}
        self.raised = 0  # alarms raised by this process
        self.limited = False  # the host asked this process to ask less
        self.missing: set = set()  # repositories the ledger knows and the host does not show now
        self.ledger = platform.path(PROFILE) / "ledger"
        self.laws = Laws(**json.loads((self.ledger / "laws.json").read_text()))
        self.s = json.loads((self.ledger / "state.json").read_text())
        if isinstance(self.s.get("child_closings"), list):
            self.s["child_closings"] = dict.fromkeys(self.s["child_closings"], "accepted")
        self.beings: dict = self.s["beings"]
        if not isinstance(self.p, LocalPlatform):
            self.p.births_pending = self.s.get("births_pending", {})
            self.p.threads_pending = self.s.setdefault("threads_pending", {})
            self.p.comments_single = {repo for repo, tried in self.s.get("comments_unread", {}).items() if tried >= UNREAD}
            self.p.comments_alone = set(self.s.get("comments_alone", []))
            self.p.intend, self.p.said = self.intend, self.said
            self.p.discussion_ids = self.s.setdefault("discussion_ids", {})
            self.p.locks_pending = self.s.setdefault("locks_pending", {})
            self.p.categories_warned = self.s.setdefault("categories_warned", [])
            self.p.unknown(self.beings)  # asked by name before anything reads: a process that plays no round would trust the host's list alone
        first = next(iter(self.minds), "random")  # a ledger written before these fields existed
        older = {"pending": None, "started": 0, "size": 0, "began": self.laws.epoch, "alarms": [], "age": 1, "clear_rest": {},
                 "silent_since": None, "minds": [first], "rejected": [], "unrest": 0,
                 "pulse": {"wakings": 0, "meetings": 0, "circling": 0}} | dict(MENDING)  # fmt: skip
        for name in ("patches", "recent"):
            if not (self.ledger / f"{name}.jsonl").exists():
                (self.ledger / f"{name}.jsonl").write_text("")
        self.s |= {k: v for k, v in older.items() if k not in self.s}
        if "beginning" not in self.s:  # where the text of the big bang ended when it was first written
            first_text = gitutil.git(platform.path(UNIVERSE), "log", "--diff-filter=A", "--format=%H", "--", "BIG_BANG.md").split()[-1]
            self.s["beginning"] = len(gitutil.git(platform.path(UNIVERSE), "show", f"{first_text}:BIG_BANG.md").rstrip())
        for alarm in self.s["alarms"]:
            alarm.setdefault("kind", "")
            alarm.setdefault("mended", False)
        for name, being in self.beings.items():
            being.setdefault("mind", self.s["minds"][0])
            if name == UNIVERSE:
                being.setdefault("eternal", True)
        self.chronicle = self._lines("chronicle")
        self.interventions = self._lines("interventions")
        self.patches = self._lines("patches")  # every time the universe rewrote a part of its own program
        self.recent = self._lines("recent")  # the decisions of the last days, to rehearse a rewritten function on
        self.rehearsal = False
        self.new_commits: list[dict] = []
        self.seq = 0  # tick commits within this round, to keep simulated time moving

    # ---------------------------------------------------------------- small helpers

    def _lines(self, name: str) -> list[dict]:
        return [json.loads(line) for line in (self.ledger / f"{name}.jsonl").read_text().splitlines()]

    def living(self) -> list[str]:
        return [n for n, b in self.beings.items() if b["alive"]]

    def rng(self, purpose: str) -> random.Random:
        return random.Random(f"{self.laws.seed}:{purpose}:{self.s['round']}:{self.s['tick']}")

    def now(self) -> int:
        if not self.laws.epoch:
            return int(time.time())
        self.seq += 1
        return self.laws.epoch + self.s["round"] * (86400 // self.laws.rounds_per_day) + self.seq * 20

    def day(self) -> int:
        return self.s["round"] // self.laws.rounds_per_day

    def tell(self, line: str, actor: str | None = None, to: list[str] | None = None) -> None:
        """Append to the chronicle: the public record that beings perceive as news."""
        self.chronicle.append({"i": len(self.chronicle) + 1, "round": self.s["round"], "actor": actor, "to": to or [], "line": line})

    def commit(self, repo: str, paths: list[str], message: str, author: str | None) -> str:
        """Every commit the tick makes goes through here and into the ledger."""
        sha = gitutil.commit(self.p.path(repo), paths, message, author, self.now())
        self.record(repo, sha, message.splitlines()[0])
        return sha

    def record(self, repo: str, sha: str, what: str, main: bool = True) -> None:
        self.new_commits.append({"repo": repo, "sha": sha, "round": self.s["round"], "what": what})
        if main:
            self.s["heads"][repo] = gitutil.head(self.p.path(repo))

    def cost(self, action: str) -> int:
        extra = TOOLS[action][0]
        return getattr(self.laws, extra) if isinstance(extra, str) else extra * self.laws.effort

    def handle(self, thread: dict) -> str:
        return f"{thread['repo']}#{thread['number']}"

    def threads(self) -> list[dict]:
        """Perception: only what the tick itself put there on behalf of an inhabitant exists."""
        out = []
        for thread in self.p.threads():
            if thread["by"] != self.p.me or thread["author"] not in self.beings:
                continue
            for key in ("comments", "reactions", "reviews"):
                thread[key] = [x for x in thread[key] if x["by"] == self.p.me and x["author"] in self.beings]
            if self.handle(thread) in self.s.get("child_closings", []):
                thread["state"] = self.s["child_closings"][self.handle(thread)]
            out.append(thread)
        return out

    def find(self, handle: str, among: list[dict] | None = None) -> dict:
        """A thread by its id. A bare name, or nothing, is understood only if exactly one thread can be meant."""
        handle = handle.strip().lower()
        match = HANDLE_RE.match(handle)
        thread = self.p.thread(match[1], int(match[2])) if match and match[1] in self.beings else None
        if not match:
            among = [t for t in self.threads() if t["state"] == "open"] if among is None else among
            meant = [t for t in among if not handle or handle in (t["repo"], t["author"])]
            thread = meant[0] if len(meant) == 1 else None
        if not thread or thread["by"] != self.p.me or thread["author"] not in self.beings:
            raise Refusal(f"there is no thread {handle!r}; a thread is named like bob#3")
        for key in ("comments", "reactions", "reviews"):
            thread[key] = [x for x in thread[key] if x["by"] == self.p.me and x["author"] in self.beings]
        return thread

    def other(self, name: str, target: str) -> str:
        target = target.strip().lower()
        if target == name or target not in self.beings:
            raise Refusal(f"there is no other being called {target!r}")
        if not self.beings[target]["alive"]:
            raise Refusal(f"{target} is dead")
        return target

    def teach(self, name: str, *tools: str) -> None:
        being = self.beings.get(name)
        if being and being["alive"]:
            being["knows"] += [t for t in tools if t not in being["knows"]]

    def read(self, repo: str, path: str) -> str:
        file = self.p.path(repo) / path
        return file.read_text() if file.is_file() else ""

    # ---------------------------------------------------------------- laws of nature

    def audit(self) -> None:
        """Causality and the intervention ledger: every commit that no tick made is recorded."""
        for repo in [*self.beings, PROFILE]:
            path = self.p.path(repo)
            old = self.s["state_parent"] if repo == PROFILE else self.s["heads"].get(repo, "")
            new = gitutil.head(path)
            if repo == PROFILE:  # its newest commit by the tick cannot contain its own hash: all after it are foreign
                foreign = gitutil.commits_between(path, old)[1:] if not old or gitutil.is_ancestor(path, old, new) else None
            elif new == old:
                continue
            else:
                foreign = gitutil.commits_between(path, old) if gitutil.is_ancestor(path, old, new) else None
            if foreign is None:
                self.intervene_record(repo, new, "history rewritten", None, self.now())
            for item in foreign or []:
                self.intervene_record(repo, item["sha"], "foreign commit", None, int(item["time"]))
            if repo != PROFILE:
                self.s["heads"][repo] = new
                if foreign is None or foreign:
                    self.tell(f"Something changed in {repo} that no inhabitant did.")

    def intervene_record(self, repo: str, sha: str, kind: str, reason: str | None, when: int) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
        self.interventions.append({"n": len(self.interventions) + 1, "time": stamp, "round": self.s["round"],
                                   "repo": repo, "sha": sha, "kind": kind, "reason": reason})  # fmt: skip

    def check_threads(self) -> None:
        """A thread the world remembers and the host does not show is told once, asked for again, and forgotten only when a later load, eight rounds on, misses it again."""
        if isinstance(self.p, LocalPlatform):
            return
        pending, missing = self.s["threads_pending"], self.s.get("threads_missing", {})
        for handle in self.p.threads_found:
            missing.pop(handle, None)
        for handle in sorted(h for h in self.p.threads_missing if h in pending):
            if handle not in missing:
                missing[handle] = self.s["round"]
                self.alarm(f"the remembered thread could not be read: {handle}", HOST)
            elif self.s["round"] - missing[handle] >= 8:
                self.alarm(f"the remembered thread was dropped after 8 rounds without appearing in a list: {handle}", HOST)
                del pending[handle]
        self.p.threads_missing.clear()  # a cached absence cannot grow old on its own
        self.p.threads_found.clear()
        missing = {h: r for h, r in missing.items() if h in pending}
        if missing:
            self.s["threads_missing"] = missing
        else:
            self.s.pop("threads_missing", None)

    def check_comments(self) -> None:
        if isinstance(self.p, LocalPlatform):
            return
        missing, dropped, newly = self.s.get("comments_missing", {}), set(), 0
        for id_, found in self.p.comments_seen.items():
            if found:
                missing.pop(id_, None)
            elif id_ not in missing:
                missing[id_] = self.s["round"]
                newly += 1
            elif self.s["round"] - missing[id_] >= 8:
                dropped.add(id_)
                del missing[id_]
        self.p.comments_seen.clear()  # a cached absence cannot grow old on its own
        for id_ in sorted(self.p.comments_alone - set(self.s.get("comments_alone", []))):
            self.alarm(f"a remembered comment could not be read even alone and is taken for missing: {id_}", HOST)
        self.p.comments_alone -= dropped
        if dropped:
            for handle, ids in list(self.p.comment_ids.items()):
                self.p.comment_ids[handle] = [id_ for id_ in ids if id_ not in dropped]
                if not self.p.comment_ids[handle]:
                    del self.p.comment_ids[handle]
            self.s["comments_gone"] = self.s.get("comments_gone", 0) + len(dropped)
        count = sum(round_ == self.s["round"] for round_ in missing.values())
        if newly and count > 5 and not any(a["round"] == self.s["round"] and a["what"].startswith("comments newly missing:") for a in self.s["alarms"]):
            self.alarm(f"comments newly missing: {count}", HOST)
        unknown = self.s.get("comments_unknown", {})
        for handle, count in self.p.comments_unknown.items():
            if count > unknown.get(handle, 0):
                self.alarm(f"comments the world does not know in {handle}: {count}", HOST)
            if count:
                unknown[handle] = count
            else:
                unknown.pop(handle, None)
        self.p.comments_unknown.clear()
        for key, value in (("comments_missing", missing), ("comments_unknown", unknown), ("comments_alone", sorted(self.p.comments_alone))):
            if value:
                self.s[key] = value
            else:
                self.s.pop(key, None)

    def intend(self, handle: str, digest: str) -> None:
        """On the host: before a word is written, the ledger says that it will be. A run may die between the host's yes and the saving of the word's id."""
        self.s.setdefault("saying", []).append({"thread": handle, "hash": digest, "round": self.s["round"], "tried": 0})
        self.close()

    def said(self, handle: str, digest: str) -> None:
        left = [i for i in self.s.get("saying", []) if (i["thread"], i["hash"]) != (handle, digest)]
        if left:
            self.s["saying"] = left
        else:
            self.s.pop("saying", None)

    def reconcile(self) -> bool:
        """Words a died run meant to write: one that reached the host is taken in, one that did not is forgotten. True: the host gave no answer, the round waits."""
        for intent in list(self.s.get("saying", [])):
            repo, number = intent["thread"].split("#")
            intent["tried"] += 1
            if self.s["round"] - intent["round"] > 8 or intent["tried"] > 8:
                self.alarm(f"a word meant for {intent['thread']} could not be looked for and is given up", HOST)
            else:
                try:
                    self.p.find_said(repo, int(number), intent["hash"])
                except PlatformError:
                    self.alarm(f"a word meant for {intent['thread']} could not be looked for: the round waits", HOST)
                    self.close()
                    return True
            self.said(intent["thread"], intent["hash"])
        return False

    def absent(self) -> bool:
        """On the host: whether a repository the ledger knows is not shown now. Then the round is not played, nobody is taken for gone and nothing is forgotten."""
        self.p.unknown(self.s.get("births_pending", {}))  # one that a died run made is found by its name, whatever the list says
        self.missing = set(self.p.unknown(self.beings))
        if self.missing:
            self.alarm(f"the host does not show the repository of {', '.join(sorted(self.missing))}: the round waits", HOST)
            self.close()
        return bool(self.missing)

    def unread(self) -> bool:
        """On the host: whether the world's own comments cannot be read now. Then the round is not played and nothing is forgotten."""
        if isinstance(self.p, LocalPlatform):
            return False
        try:
            self.p.threads()
        except Unread as error:
            tried = self.s.setdefault("comments_unread", {})
            tried[error.repo] = tried.get(error.repo, 0) + 1
            if tried[error.repo] >= UNREAD:
                self.p.comments_single.add(error.repo)
            if tried[error.repo] % 8 == 1:  # told at once, and again as long as it lasts
                self.alarm(f"{error}: the round waits (tried {tried[error.repo]} times)", HOST)
            self.close()
            return True
        self.s.pop("comments_unread", None)
        return False

    def check_locks(self) -> None:
        if isinstance(self.p, LocalPlatform):
            return
        for handle, attempt in list(self.p.locks_pending.items()):
            if attempt["last"] >= self.s["round"]:
                continue
            repo, number = handle.split("#")
            attempt["last"] = self.s["round"]
            try:
                if self.s["round"] - attempt["opened"] > 8:
                    raise PlatformError("the lock waited too long")
                self.p.lock_thread(repo, int(number))
            except PlatformError:
                if self.s["round"] - attempt["opened"] >= 8:
                    self.alarm(f"the thread lock was dropped after 8 rounds: {handle}", HOST)
                    del self.p.locks_pending[handle]
            else:
                del self.p.locks_pending[handle]

    def check_platform(self) -> None:
        if not isinstance(self.p, LocalPlatform):
            for notice in self.p.notices:
                self.alarm(notice, HOST)
            self.p.notices.clear()
            for handle in [h for h in self.p.discussion_ids if h not in self.p.threads_pending and h not in self.p.locks_pending]:
                del self.p.discussion_ids[handle]  # kept only while a conversation waits to be listed or locked

    def limit_interactions(self) -> None:
        if isinstance(self.p, LocalPlatform) or self.p.private:
            return
        days = self.s.setdefault("interactions_days", {})
        failed = self.s.setdefault("interactions_failed", [])
        for repo in dict.fromkeys([PROFILE, UNIVERSE, *self.living()]):
            if days.get(repo) == self.day():
                continue
            days[repo] = self.day()
            try:
                self.p.limit_interactions(repo)
            except PlatformError:
                if repo not in failed:
                    self.alarm(f"the interaction limit could not be renewed: {repo}", HOST)
                    failed.append(repo)
            else:
                if repo in failed:
                    failed.remove(repo)

    def sweep(self) -> None:
        """Voices from outside do not exist. Their threads are closed unread, at no cost to anyone."""
        foreign = [t for t in self.p.threads() if t["by"] != self.p.me and t["state"] == "open"]
        self.check_threads()
        self.check_comments()
        self.check_platform()
        host = not isinstance(self.p, LocalPlatform)
        if host:
            foreign.sort(key=lambda t: (t.get("created_at", ""), t["repo"], t["number"]))
        failed, closed = [], 0
        for thread in foreign[:FOREIGN] if host else foreign:
            try:
                self.p.close_thread(thread["repo"], thread["number"], "ignored")
            except PlatformError:
                handle = self.handle(thread)
                failed.append(handle)
                if handle not in self.s.get("foreign_closings", []):
                    self.alarm(f"a foreign thread could not be closed: {handle}", HOST)
            else:
                self.s["ignored"] += 1
                closed += 1
        if host:
            failed += [self.handle(t) for t in foreign[FOREIGN:] if self.handle(t) in self.s.get("foreign_closings", [])]
            if len(foreign) > FOREIGN or self.p.foreign_more:
                waiting = ("more than " if self.p.foreign_more else "") + str(len(foreign) - closed)
                self.alarm(f"foreign threads still waiting: {waiting}", HOST)
        if failed:
            self.s["foreign_closings"] = failed
        else:
            self.s.pop("foreign_closings", None)

    def dawn(self) -> None:
        laws, rng = self.laws, self.rng("dawn")
        self.s["births_today"] = self.s["clarity_today"] = 0
        budget = laws.budget_per_day
        if laws.chance:
            budget = self.chance(rng, budget)
        mortal = [n for n in self.living() if not self.beings[n].get("eternal")]
        self.s["silent_since"] = None if mortal else self.s["silent_since"] if self.s["silent_since"] is not None else self.s["round"]
        if not mortal and self.s["round"] - self.s["silent_since"] >= laws.silence_days * laws.rounds_per_day:
            self.s["age"] += 1
            self.mark(UNIVERSE, f"age-{self.s['age']}")
            self.tell(f"After a long silence a new age begins, the age {self.s['age']}.")
            self.arrive(rng)
        living = self.living()
        self.limit_interactions()
        share = self.soft("share", budget, {n: 1 + laws.luck * (2 * rng.random() - 1) for n in living})  # never more than the budget
        for name in living:
            being = self.beings[name]
            being["energy"] = min(laws.energy_cap, being["energy"] + share[name])
            being["missed"] = 0
        for thread in self.threads():
            age = self.s["round"] - thread["opened"]
            if thread["kind"] == "child" and thread["state"] == "open":
                if age >= laws.proposal_days * laws.rounds_per_day and not any(b["wish"] == self.handle(thread) for b in self.s.get("births_pending", {}).values()):
                    self.settle_child(thread, "expired")
            elif thread["kind"] == "law" and thread["state"] == "open" and age >= laws.rounds_per_day:
                self.settle_law(thread, age >= laws.proposal_days * laws.rounds_per_day)

    def settle_law(self, thread: dict, last_day: bool) -> None:
        """An amendment comes true when enough others spoke for it and those for it, its author among them, outnumber those against."""
        voice = {r["author"]: r["emoji"] for r in thread["reactions"] if r["emoji"] in ("+1", "-1") and r["author"] != thread["author"]}
        yes, no = list(voice.values()).count("+1"), list(voice.values()).count("-1")
        field, low, high, step = AMENDABLE[thread["law"]]
        old = getattr(self.laws, field)
        new = type(low)(min(high, max(low, round(old + (step if thread["mode"] == "more" else -step), 2))))
        if yes >= self.laws.voices_needed and yes + 1 > no:
            self.rule(replace(self.laws, **{field: new}))
            self.close_thread(thread["repo"], thread["number"], "passed")
            self.tell(f"The law of {thread['law']} changed from {old} to {new}, as {thread['author']} asked and {yes} others wished.", None, [thread["author"]])
        elif last_day:
            self.close_thread(thread["repo"], thread["number"], "expired")

    def rule(self, laws: Laws) -> None:
        """The one place where a law changes: never outside its bounds, and written down where all can read it."""
        self.laws = laws.bounded()
        (self.ledger / "laws.json").write_text(json.dumps(self.laws.to_dict(), indent=1) + "\n")
        (self.p.path(UNIVERSE) / "LAWS.md").write_text(self.laws.written())
        if gitutil.git(self.p.path(UNIVERSE), "status", "--porcelain", "LAWS.md").strip():
            self.commit(UNIVERSE, ["LAWS.md"], "the laws were amended", None)

    def chance(self, rng: random.Random, budget: int) -> int:
        """Arrivals, good and bad days, echoes. In a world that stands still they come more often and harder."""
        unrest = self.s["unrest"]
        omens = self.soft("omens", [rng.random(), rng.random(), rng.random()], unrest, self.laws.chance_strength)
        if omens["arrive"] and self.s["births_today"] < self.laws.births_per_day:
            self.arrive(rng, other_mind=unrest >= 2)
        if omens["light"] != 1:
            self.tell(f"The light is {'strong' if omens['light'] > 1 else 'weak'} today.")
            budget = int(budget * omens["light"])
        quotes = [e["line"] for e in self.chronicle if e["actor"] and '"' in e["line"]]
        if quotes and omens["echo"]:
            self.tell("An echo of the past passes through the world: " + rng.choice(quotes))
        return budget

    def arrive(self, rng: random.Random, other_mind: bool = False) -> None:
        name = self.name([], [], rng)
        drawn = {k: rng.choice(v) for k, v in TRAITS.items()}
        nature = f"I am {name}. I came from nowhere. I am {drawn['temper']}. I want {drawn['desire']}. I fear {drawn['fear']}."
        mind = self.inherit(self.living(), rng)
        if other_mind:  # a stranger to a world that stands still thinks with the mind that went in circles least
            stuck = Counter(self.s.get("stuck", {}))
            mind = min([k for k in self.s["minds"] if k in self.minds] or [mind], key=lambda k: (stuck[k], rng.random()))
        self.birth(name, nature, [], self.laws.child_energy, list(INNATE), mind)
        self.tell(f"A stranger called {name} arrived from nowhere.")

    def dusk(self) -> None:
        pulse, was = self.s["pulse"], self.s["unrest"]
        still = pulse["meetings"] == 0 or pulse["circling"] * 10 >= pulse["wakings"] * 3  # the measure is core: nothing rewrites it
        self.mending(still)
        self.s["unrest"] = min(self.laws.unrest_cap, was + 1) if still else max(0, was - 1)
        if self.s["unrest"] >= 2 > was:
            self.tell("The world stands still, and something in it grows restless.")
        elif was and not self.s["unrest"]:
            self.tell("The world moves again, and it grows calm.")
        self.s["stuck"] = pulse.get("stuck", {})
        self.s["pulse"] = {"wakings": 0, "meetings": 0, "circling": 0}
        for name in self.living():
            being = self.beings[name]
            hungry = being["missed"] * 2 >= self.laws.rounds_per_day
            being["hungry_days"] = being["hungry_days"] + 1 if hungry else 0
            if being["hungry_days"] >= self.laws.hungry_days_to_die and not being.get("eternal"):
                self.die(name)
        if self.log_dir:
            row = {"day": self.day(), "round": self.s["round"], "energy": {n: self.beings[n]["energy"] for n in self.living()},
                   "hungry": {n: self.beings[n]["hungry_days"] for n in self.living()},
                   "minds": {n: self.beings[n]["mind"] for n in self.living()}}  # fmt: skip
            with (self.log_dir / "days.jsonl").open("a") as file:
                file.write(json.dumps(row) + "\n")

    def die(self, name: str) -> None:
        self.beings[name] |= {"alive": False, "died": self.s["round"]}
        self.s["pulse"]["meetings"] += 1
        self.mark(name, "died")
        self.p.archive_repository(name)
        self.tell(f"{name} has died of hunger. What {name} wrote remains and can be read.")

    def mark(self, repo: str, tag: str) -> None:
        """A life event as a tag on the being's history: born, first-child, died, age-2."""
        gitutil.git(self.p.path(repo), "tag", tag, check=False)

    def fame(self) -> list[str]:
        """The living that others turned to most often lately. Fame is given by others, never taken."""
        counts = {n: 0 for n in self.living()}
        for event in self.chronicle[-200:]:
            for name in event["to"]:
                if name in counts and event["actor"] != name:
                    counts[name] += 1
        return [n for n in sorted(counts, key=lambda n: -counts[n]) if counts[n]][:6]

    def name(self, parents: list[str], wishes: list[str], rng: random.Random | None = None) -> str:
        """The cast first, in order. After that those who bring a being forth choose: one word no being ever had."""
        wishes = [w.strip().lower() for w in wishes]
        taken = self.beings.keys() | self.s.get("births_pending", {}).keys()
        free = [w for w in wishes if NAME_RE.match(w) and w not in taken and w not in PERSONS and not unspeakable(w)]
        free = [w for w in free if w not in RESERVED or (w == "world" and parents == [UNIVERSE])]
        if parents == [UNIVERSE] and free:  # what the universe brings forth alone, it names
            return free[0]
        for name in [*PERSONS, *free]:
            if name not in taken:
                return name
        if rng is None:
            raise Refusal("the old names are used up: the new being needs a name of one word that no being ever had")
        while True:
            name = "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 3)))
            if name not in taken and name not in RESERVED:
                return name

    def birth(self, name: str, nature: str, parents: list[str], energy: int, knows: list[str], mind: str, wish: str = "", cost: int = 0) -> None:
        """The one place where a repository comes into existence. The brake is physical."""
        if name not in self.s.get("births_pending", {}) and self.s["births_today"] >= self.laws.births_per_day:
            raise Refusal("the void yields no more beings today")
        if not isinstance(self.p, LocalPlatform):
            self.p.births_pending = self.s.setdefault("births_pending", {})
            if name not in self.p.births_pending:
                self.p.births_pending[name] = {"name": name, "nature": nature, "parents": parents, "energy": energy, "knows": knows,
                                              "mind": mind, "wish": wish, "cost": cost, "round": self.s["round"], "when": self.now()}
            record = self.p.births_pending[name]
            if "when" not in record:  # an older record has never been given a reproducible first commit
                record["when"] = self.now()
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "birth"
                gitutil.init(path)
                record["sha"] = birth_commit(path, record)
            self.close()  # a fresh clone must expect this very birth before the host can receive it
        try:
            self.p.create_repository(name, "")
        except PlatformError as error:
            if not isinstance(self.p, LocalPlatform) and not error.uncertain:
                self.forget_birth(name)
                self.close()
            raise
        if isinstance(self.p, LocalPlatform):
            (self.p.path(name) / "NATURE.md").write_text(nature + "\n")
            self.beings[name] = new_being(self.s["round"], "NATURE.md", parents, energy, knows) | {"mind": mind}
            self.commit(name, ["NATURE.md"], f"{name} comes into being", parents[0] if parents else None)
            self.mark(name, "born")
        else:
            sha = birth_commit(self.p.path(name), record)
            if sha != record["sha"]:
                raise PlatformError("the birth commit differs from its record", uncertain=True)  # the record stays and its alarm will stand
            self.mark(name, "born")
            self.p.sync(name)
            self.beings[name] = new_being(self.s["round"], "NATURE.md", parents, energy, knows) | {"mind": mind}
            self.record(name, sha, f"{name} comes into being")
            self.s.setdefault("birth_openings", []).append(name)
        for parent in parents:
            self.mark(parent, "first-child")  # only the first one sticks: a tag cannot be moved
        self.s["births_today"] += 1
        self.s["pulse"]["meetings"] += 1
        self.forget_birth(name)

    def forget_birth(self, name: str) -> None:
        pending = self.s.get("births_pending", {})
        pending.pop(name, None)
        if not pending:
            self.s.pop("births_pending", None)

    def make_births(self) -> None:
        for name, record in list(self.s.get("births_pending", {}).items()):
            try:
                self.birth(**{k: v for k, v in record.items() if k not in ("round", "when", "sha")})
            except PlatformError as error:
                if name not in self.s.get("births_pending", {}):  # the host said no, or what stands there is not the world's own: told, not lost in silence
                    self.alarm(f"a birth could not be made up for: {name}", HOST if error.status or error.limited else "waking broke")
                elif self.s["round"] - record["round"] >= BIRTH_WAIT:
                    self.alarm(f"a birth is still outstanding: {name}", "waking broke")
                continue
            parents, wish = record["parents"], record["wish"]
            if parents:  # it pays what it has; the rest lapses, for nobody dies of a birth made up for
                self.beings[parents[-1]]["energy"] -= min(record["cost"], max(self.beings[parents[-1]]["energy"], 0))
            if wish:
                self.s.setdefault("child_closings", {})[wish] = "accepted"
                self.s["pulse"]["meetings"] += 1  # the acceptance, in addition to the birth itself
                self.tell(f"{parents[0]} and {parents[1]} had a child called {name}.", parents[1], [parents[0]])
            elif parents:
                self.tell(f'{parents[0]} brought forth a new being called {name}. Its nature: "{excerpt(record["nature"], 160)}"', parents[0])
            else:
                self.tell(f"A stranger called {name} arrived from nowhere.")
            self.alarm(f"a birth was made up for: {name}", "waking broke", True)
            self.close()
            if wish:
                self.close_children()

    # ---------------------------------------------------------------- the round

    def close_children(self) -> None:
        for handle, state in list(self.s.get("child_closings", {}).items()):
            repo, number = handle.split("#")
            self.close_thread(repo, int(number), state)

    def close_thread(self, repo: str, number: int, state: str) -> None:
        handle = f"{repo}#{number}"
        try:
            self.p.close_thread(repo, number, state)
        except PlatformError:
            self.s.setdefault("child_closings", {})[handle] = state
            self.alarm(f"the wish {handle} has a child but could not be closed" if state == "accepted" else f"the thread {handle} could not be closed as {state}", "waking broke")
        else:
            self.s.get("child_closings", {}).pop(handle, None)
        if self.s.get("child_closings") == {}:
            del self.s["child_closings"]

    def open_births(self) -> None:
        if isinstance(self.p, LocalPlatform) or not self.s.get("birth_openings"):
            return
        saved = json.loads(gitutil.git(self.p.path(PROFILE), "show", "HEAD:ledger/state.json"))
        for name in list(self.s["birth_openings"]):
            if name not in saved.get("birth_openings", []) or name not in saved["beings"] or name in saved.get("births_pending", {}):
                continue
            try:
                self.p.sync(PROFILE)  # a local save whose push failed is not yet a booking on the host
                self.p.open_birth(name)
            except PlatformError:
                self.alarm(f"the doors of {name} could not be opened", "waking broke")
            else:
                self.s["birth_openings"].remove(name)
        if self.s["birth_openings"] == []:
            del self.s["birth_openings"]

    def round(self, clock: float | None = None) -> bool:
        """One round. It can die at any point and be started again: the ledger is written after every waking.

        Given a clock (seconds), the round is spread evenly over its share of the day and only those whose turn
        has come wake; False means there is more of it to come. Lost time is not made up for: it is a longer day.
        """
        if not isinstance(self.p, LocalPlatform) and (self.absent() or self.reconcile()):
            return True
        if self.unread():
            return True
        self.open_births()
        self.close_children()
        phase = self.s["round"] % self.laws.rounds_per_day
        doing = self.p.path(PROFILE) / ".doing"
        span = 86400 / self.laws.rounds_per_day
        if self.s["pending"] is None:
            if clock is not None and clock < self.s["started"] + span:
                return False
            self.check_locks()
            self.audit()
            self.sweep()
            self.check()
            self.admit()
            if phase == 0:
                self.dawn()
            self.s["pending"] = self.living()
            self.rng("order").shuffle(self.s["pending"])
            self.s["started"], self.s["size"] = clock or 0, len(self.s["pending"])
            self.close()
        elif self.s.get("doing") or doing.exists():
            self.recover(self.s.get("doing") or doing.read_text().strip())
        else:
            self.audit()  # between two runs of one round anything may have happened
        self.make_births()
        while self.s["pending"]:
            turn = self.s["size"] - len(self.s["pending"])
            if clock is not None and clock < self.s["started"] + turn * span / self.s["size"]:
                return False
            name = self.s["pending"][0]
            if self.beings[name]["alive"]:
                doing.write_text(name)
                if not isinstance(self.p, LocalPlatform):  # a fresh clone must know before any deed can reach the host
                    self.s["doing"] = name
                    self.close()
                try:
                    self.tick(name)
                except Exception as error:  # walter: one broken waking must not stop time for everyone
                    self.alarm(f"the waking of {name} broke ({type(error).__name__}) and was skipped", "waking broke")
                    self.tidy()
            self.s["pending"].pop(0)
            self.s.pop("doing", None)
            self.close()
            doing.unlink(missing_ok=True)
            if self.limited and self.s["pending"]:
                return False  # the others wake in the next run, in the same round
        if phase == self.laws.rounds_per_day - 1:
            self.dusk()
        self.s["round"] += 1
        self.s["pending"] = None
        self.close()
        return True

    # ---------------------------------------------------------------- walter, the warden

    def alarm(self, what: str, kind: str, mended: bool = False) -> None:
        """Something the warden saw. What he mended himself is only noted; anything else makes the run fail for all to see.

        `kind` is one of a few fixed words and never holds anything a being wrote.
        """
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now()))
        if not any(a["round"] == self.s["round"] and a["what"] == what for a in self.s["alarms"]):
            self.s["alarms"].append({"time": stamp, "round": self.s["round"], "what": what, "kind": kind, "mended": mended})
        self.raised += not mended

    def tidy(self) -> None:
        """Put every working copy back on its main branch, without touching history."""
        for repo in self.beings:
            path = self.p.path(repo)
            gitutil.git(path, "merge", "--abort", check=False)
            gitutil.git(path, "checkout", "-q", "-f", "main", check=False)
            self.s["heads"][repo] = gitutil.head(path)

    def recover(self, name: str) -> None:
        """A waking died half way. What it left behind is kept and named; its turn is over."""
        left = [repo for repo in self.beings if gitutil.head(self.p.path(repo)) != self.s["heads"].get(repo)]
        self.alarm(f"the waking of {name} died half way" + (f"; it left commits in {', '.join(left)}" if left else ""), "run died", True)
        self.tidy()
        if self.s["trial"]:
            self.back("a run died while it was on trial")
        if self.s["pending"] and self.s["pending"][0] == name:
            self.s["pending"].pop(0)
        self.s.pop("doing", None)
        self.close()

    def admit(self) -> None:
        """A mind nobody has thought with yet must pass an entrance test before it can appear in a newborn."""
        for key, mind in self.minds.items():
            if key in self.s["minds"] or key in self.s["rejected"]:
                continue
            start, valid = time.monotonic(), True
            for name in (self.living() * 3)[:3]:
                prompt, hints = self.perceive(name, peek=True)
                decision, _ = mind.decide(SYSTEM, prompt, schema(hints), 1, hints)
                valid = valid and isinstance(decision, dict) and decision.get("action") in hints["actions"]
            if valid and (time.monotonic() - start) / 3 <= self.laws.entrance_seconds:
                self.s["minds"].append(key)
            else:
                self.s["rejected"].append(key)
                self.alarm(f"the mind {key} failed the entrance test and will not appear", "mind refused", True)

    def inherit(self, parents: list[str], rng: random.Random) -> str:
        """A newborn thinks with the mind of one parent. Now and then it is another admitted mind: a mutation."""
        key = self.beings[rng.choice(parents)]["mind"]
        others = [k for k in self.s["minds"] if k != key and k in self.minds]
        return rng.choice(others) if others and rng.random() < self.laws.mutation_chance else key

    def check(self) -> None:
        """Is the ledger consistent with the world it describes? The ledger is right; what can be put right, is."""
        if self.laws != self.laws.bounded():
            self.rule(self.laws)
            self.alarm("a law was outside its bounds; put right", "law out of bounds", True)
        for name, being in self.beings.items():
            if not self.p.path(name).is_dir():
                self.alarm(f"the repository of {name} is missing", "repository missing")
            elif being["alive"] == self.p.repository(name)["archived"]:
                self.p.archive_repository(name, not being["alive"])
                self.alarm(f"{name} was {'alive but archived' if being['alive'] else 'dead but not archived'}; put right", "ledger mismatch", True)
            if not 0 <= being["energy"] <= self.laws.energy_cap:
                being["energy"] = max(0, min(self.laws.energy_cap, being["energy"]))
                self.alarm(f"the energy of {name} was out of bounds; put right", "ledger mismatch", True)

    # ---------------------------------------------------------------- the universe mends its own program

    def soft(self, name: str, *args):
        """The answer of a soft function: of its rewritten text while that holds, else of the function the world began with."""
        held = self.s["patches"].get(name)
        if held:
            try:
                source = (self.ledger / "patches" / f"{held[0]}-{name}.py").read_text()
                if hashlib.sha256(source.encode()).hexdigest() != held[1]:
                    raise soft.Broke("its text is not the one that was tried")
                return soft.run(name, source, args)
            except (OSError, ValueError, soft.Broke) as broke:  # the reason becomes public: never a word of the machine
                self.back(f"the rewritten {name} could not be used: {broke if isinstance(broke, soft.Broke) else 'its text could not be read'}", name)
        return soft.BORN[name](*args)

    def deeds(self, name: str) -> str:
        """The mark of what a soft function does now: of its rewritten text while that holds, else of the one the world began with."""
        held = self.s["patches"].get(name)
        try:
            return soft.deeds(name, (self.ledger / "patches" / f"{held[0]}-{name}.py").read_text() if held else None)
        except (OSError, ValueError, soft.Broke):
            return soft.deeds(name, None)

    def back(self, why: str, name: str | None = None) -> None:
        """Return to the last program under which time passed and something happened."""
        trial = self.s["trial"]
        if name and not (trial and trial["function"] == name):  # one that had been kept broke: it alone goes
            number = self.s["patches"][name][0]
            self.s["patches"] = {k: v for k, v in self.s["patches"].items() if k != name}
            self.s["good"] = {k: v for k, v in self.s["good"].items() if k != name}
        else:  # the one on trial failed: back to the program under which the world last moved
            number = trial["n"]
            self.s["patches"], self.s["trial"] = dict(self.s["good"]), None
        for row in self.patches:
            if row["n"] == number:
                row |= {"state": "taken back", "reason": why, "until": self.s["round"]}
        self.alarm(f"a rewritten part of the program was taken back: {why}", "patch taken back", True)

    def mending(self, still: bool) -> None:
        """At dusk: judge a rewritten function on trial, or ask for one when nothing else has helped for days."""
        s, per_day = self.s, self.laws.rounds_per_day
        s["stuck_days"] = s["stuck_days"] + 1 if still and s["unrest"] >= self.laws.unrest_cap else 0
        trial = s["trial"]
        if trial:
            trial["moved"] = 0 if still else trial["moved"] + 1  # days in a row that the world moved
            if s["round"] - trial["since"] >= self.laws.trial_days * per_day:
                if trial["moved"] >= 2:
                    s["good"], s["trial"] = dict(s["patches"]), None
                    next(r for r in self.patches if r["n"] == trial["n"])["state"] = "kept"
                else:
                    self.back("the world did not move under it")
            return
        loud = Counter(a["kind"] for a in s["alarms"] if not a.get("mended") and a["kind"] != HOST and a["round"] > s["round"] - 3 * per_day)
        kind = next((k for k, n in loud.most_common(1) if n >= 3), None)
        asked = self.laws.rewriting and ((s["stuck_days"] >= 3 and self.laws.chance) or kind)  # a law that no vote can reach
        if asked and not self.rehearsal and s["round"] - s["mended_at"] >= 3 * per_day:
            s["mended_at"] = s["round"]
            self.mend(f"alarm: {kind}" if kind else "the world stands still")

    def mend(self, why: str) -> None:
        """Ask the strongest mind to rewrite one soft function. It sees program text and numbers, never a word of a being."""
        row = {"n": len(self.patches) + 1, "round": self.s["round"], "why": why, "by": "", "function": "", "state": "refused"}
        self.patches.append(row)
        prompt, shape = self.mend_prompt(why)
        answer: dict = {}
        resting = self.s["clear_rest"]
        for author in [*[m for m in self.clear if resting.get(m.name, 0) <= self.s["round"]], *self.minds.values()]:
            try:  # the strongest first; one that is silent rests like after a clear moment, and the next one writes
                got, _ = author.decide(MENDER, prompt, shape, self.rng("mend").getrandbits(31), {})
            except Exception:  # whatever an author does, dusk falls
                got = None
            if isinstance(got, dict) and got.get("code"):
                answer, row["by"] = got, author.name
                break
            if author in self.clear:
                resting[author.name] = self.s["round"] + self.laws.rounds_per_day
        name, source = str(answer.get("function", "")), answer.get("code")
        row["function"] = name if name in soft.BORN else ""
        row["reason"] = soft.refuse(name, source)
        if not row["reason"]:  # the same program is never tried twice, however it is spaced or commented
            row["sha"] = hashlib.sha256(source.encode()).hexdigest()
            row["shape"] = hashlib.sha256(ast.dump(ast.parse(source)).encode()).hexdigest()
            try:  # nor one that only looks different: what a program does on the sample inputs is its mark
                row["does"] = soft.deeds(name, source)
            except soft.Broke as broke:
                row["reason"] = str(broke)
            gone = [r for r in self.patches if r["state"] == "taken back" and r.get("function") == name]
            if not row["reason"] and any(row["shape"] == r.get("shape") or row["does"] == r.get("does") for r in gone):
                row["reason"] = "it was tried before and taken back"
            elif not row["reason"] and row["does"] == self.deeds(name):
                row["reason"] = "it does what the world already does"
            row["reason"] = row["reason"] or self.rehearse(name, source)
        if row["reason"]:
            self.alarm(f"the universe tried to mend its program and could not: {row['reason']}", "no patch")
            return
        folder = self.ledger / "patches"
        folder.mkdir(exist_ok=True)
        (folder / f"{row['n']}-{name}.py").write_text(source)
        self.s["patches"] = self.s["patches"] | {name: [row["n"], row["sha"]]}
        self.s["trial"] = {"n": row["n"], "function": name, "since": self.s["round"], "moved": 0}
        row["state"] = "on trial"
        self.tell("Something in the fabric of the world changed by itself.")

    def mend_prompt(self, why: str) -> tuple[str, dict]:
        pulse = self.s["pulse"]
        texts = [inspect.getsource(born) for born in soft.BORN.values()]  # as the world began with them: no earlier answer feeds the next
        prompt = (
            f"A small world of beings is in trouble: {why if why in WHYS or why.removeprefix('alarm: ') in KINDS else 'unknown'}.\n"
            f"Numbers of today: {len(self.living())} living, {pulse['wakings']} wakings, {pulse['meetings']} meetings "
            f"(decisions, answers, births, deaths), {pulse['circling']} wakings that repeated the one before, "
            f"unrest {self.s['unrest']} of {self.laws.unrest_cap}, {self.s['stuck_days']} days at a standstill.\n\n"
            "These are the only functions you may rewrite:\n\n" + "\n\n".join(texts) + "\n\n"
            "Rewrite exactly one of them so that the world may move again. Keep its name and its arguments. It must be one "
            "plain function: no import, no name that starts with an underscore, no while, no class, and it may call only "
            f"{', '.join(soft.CALLS)} and the methods {', '.join(sorted(soft.ATTRIBUTES))}.\n"
            'Answer as JSON: "function" the name of the one you rewrite, "code" the whole new function.'
        )
        shape = {"type": "object", "properties": {"function": {"enum": list(soft.BORN)}, "code": {"type": "string"}},
                 "required": ["function", "code"], "additionalProperties": False}  # fmt: skip
        return prompt, shape

    def rehearse(self, name: str, source: str) -> str | None:
        """Play the last days again on a copy of the world with the rewritten function, in a process that holds no key."""
        with tempfile.TemporaryDirectory() as tmp:
            try:
                self.p.snapshot(Path(tmp))
            except (OSError, PlatformError):
                return "there is no copy of the world to try it on"
            (Path(tmp) / "candidate.py").write_text(source)
            start = "import sys; sys.path.append(sys.argv.pop(1)); from eve.__main__ import main; main()"
            command = [sys.executable, "-I", "-c", start, str(Path(__file__).parent.parent), "--root", tmp, "--me", str(self.p.me), "rehearse", name, str(Path(tmp) / "candidate.py")]
            try:
                done = subprocess.run(command, env={"PATH": os.environ.get("PATH", "")},
                                      capture_output=True, timeout=900)  # fmt: skip
            except subprocess.TimeoutExpired:
                return "the rehearsal did not end"
        return None if done.returncode == 0 else "the rehearsal of the last days failed"

    def close(self) -> None:
        """Write the ledger and the profile page, and commit them."""
        path = self.p.path(PROFILE)
        self.s["state_parent"] = gitutil.head(path)
        if not isinstance(self.p, LocalPlatform):
            self.check_comments()
            self.check_platform()
            (self.ledger / "comments.json").write_text(json.dumps(self.p.comment_ids, indent=1) + "\n")
        (self.ledger / "state.json").write_text(json.dumps(self.s, indent=1) + "\n")
        for name, rows in (("chronicle", self.chronicle), ("interventions", self.interventions), ("patches", self.patches), ("recent", self.recent)):
            (self.ledger / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        with (self.ledger / "commits.jsonl").open("a") as file:
            file.writelines(json.dumps(r) + "\n" for r in self.new_commits)
        self.new_commits = []
        (path / "README.md").write_text(profile.render(self))
        gitutil.commit(path, ["README.md", "ledger"], f"round {self.s['round']}", None, self.now())
        for repo in [*self.beings, PROFILE]:
            if repo not in self.missing:
                self.p.sync(repo)
        self.open_births()

    def intervene(self, target: str, path: str, text: str, reason: str) -> None:
        """The one sanctioned door for operators. It cannot be used silently."""
        if not reason.strip():
            raise ValueError("an intervention needs a reason")
        if target not in (UNIVERSE, "world") or not self.beings.get(target, {}).get("alive"):
            raise ValueError("operators may only change the universe or the world")
        file = safe_path(path) or ""
        if not file:
            raise ValueError("an intervention changes one Markdown file")
        self.audit()
        (self.p.path(target) / file).parent.mkdir(parents=True, exist_ok=True)
        (self.p.path(target) / file).write_text(text)
        when = self.now()
        sha = gitutil.commit(self.p.path(target), [file], "intervention", "operator", when)
        self.record(target, sha, "intervention")
        self.intervene_record(target, sha, "door", reason.strip(), when)
        self.tell(f"Something changed in {target} that no inhabitant did.")
        self.close()

    # ---------------------------------------------------------------- one waking

    def tick(self, name: str) -> None:
        being, laws = self.beings[name], self.laws
        self.s["tick"] += 1
        event = {"tick": self.s["tick"], "round": self.s["round"], "day": self.day(), "actor": name, "energy_before": being["energy"]}
        if being["energy"] < laws.wake_cost:
            being["missed"] += 1
            self.log(event | {"action": "sleep", "ok": False, "result": "too weak to wake", "energy_after": being["energy"]})
            return
        being["energy"] -= laws.wake_cost
        unknown = [t for t in DISCOVERY if t not in being["knows"]]
        if unknown and self.rng(f"discover:{name}").random() < laws.discovery_chance * (1 + self.s["unrest"]):
            being["knows"].append(unknown[0])
            being["last"] += f" You discovered something new you can do: {word(unknown[0])}."
        prompt, hints = self.perceive(name)
        reachable = [k for k in self.s["minds"] if k in self.minds]
        if being["mind"] not in self.minds and reachable:  # its source is gone for good: it lives on with another mind
            new = self.rng(f"remind:{name}").choice(reachable)
            self.alarm(f"the mind {being['mind']} is gone; {name} now thinks with {new}", "mind gone", True)
            being["mind"] = new
        tries, resting = [self.minds.get(being["mind"])], self.s["clear_rest"]
        crowded = len(hints["decidable"]) >= SIGHT
        if not crowded:
            being.pop("unheeded", None)
        urged = crowded and being.get("unheeded", 0) < PATIENCE  # as many wait at its place as it can see: it thinks clearly, whatever the day's share
        clearly = bool(self.clear and hints["decidable"] and (urged or self.s["clarity_today"] < laws.clarity_per_day))
        if clearly:
            self.s["clarity_today"] += not urged  # the clear minds in order; one that failed is left alone for a day, then tried again
            tries = [m for m in self.clear if resting.get(m.name, 0) <= self.s["round"]] + tries
        seed = self.rng(f"mind:{name}").getrandbits(31)
        mind, decision, meta = None, None, {"error": "no mind"}
        for mind in filter(None, tries):
            decision, meta = mind.decide(SYSTEM, prompt, schema(hints), seed, hints)
            if decision is not None or (mind not in self.clear and not meta.get("error")):
                break  # a clear mind that says nothing at all has not answered either
            if mind in self.clear:
                resting[mind.name] = self.s["round"] + laws.rounds_per_day
                self.alarm(f"the clear mind {mind.name} did not answer; the next one thinks instead, and it is tried again in a day", "clear mind silent", True)
        for key in reachable:
            if decision is not None or not meta.get("error"):
                break
            if self.minds[key] is not mind:  # for this one waking only
                self.alarm(f"the mind of {name} did not answer; it thought with {key} this once", "mind silent", True)
                mind = self.minds[key]
                decision, meta = mind.decide(SYSTEM, prompt, schema(hints), seed, hints)
        if decision is None and meta.get("error"):
            self.alarm("no mind answered; the beings sleep at no cost until one does", "no mind")
            being["energy"] += laws.wake_cost
            self.log(event | {"action": "sleep", "ok": False, "result": "no mind answered", "energy_after": being["energy"], "meta": meta})
            return
        decision = decision if isinstance(decision, dict) else {}
        action = DEEDS.get(decision.get("action"), decision.get("action"))
        told = len(self.chronicle)
        self.touched: list[str] = []
        self.met = False
        try:
            if ("comment" if action == "answer" else action) not in being["knows"]:
                raise Refusal("your thoughts were a blur and nothing came of them")
            cost = self.cost(action)
            if being["energy"] < cost:
                raise Refusal(f"you were too weak to {word(action)}: it needs {cost} energy and you had {being['energy']}")
            why = next(filter(None, (unspeakable(decision.get(k, "")) for k in ("text", "title", "path", "target"))), None)
            if why:  # the filter is a law of nature: the strength is spent and nothing is written
                being["energy"] -= cost
                raise Unspeakable(f"your words held {why}, and the world has no place for that")
            result = getattr(self, f"do_{action}")(name, self.fields(decision))
            being["energy"] -= self.cost(action)
            ok = True
        except (Refusal, PlatformError) as refusal:
            result, ok = f"It failed: {refusal}.", False
            if isinstance(refusal, PlatformError) and (refusal.status or refusal.limited or refusal.uncertain):
                # The host's doing, not a fault of the world: its words are not for a mind, and after a limit nobody else knocks in this run.
                result = "It failed: the world could not carry it out just now."
                how = "limit of the host" if refusal.limited else f"HTTP {refusal.status}" if refusal.status else "no answer"
                self.alarm(f"the host did not carry out a deed of {name} ({word(action)}): {how}", HOST)  # an alarm is public: never the host's own words
                self.limited = self.limited or refusal.limited
        for key in ("thought", "remember"):
            if unspeakable(decision.get(key, "")):
                decision = decision | {key: ""}  # such thoughts leave no trace
        self.recent = (self.recent + [{"name": name, "decision": decision}])[-2 * laws.rounds_per_day * max(1, len(self.living())) :]
        if action == "decide" and ok:
            being.pop("unheeded", None)
        elif crowded and clearly and mind in self.clear:  # only a clear thought counts; counted on through the days, until it decides or its place is no longer full
            being["unheeded"] = being.get("unheeded", 0) + 1
        being["last"] = f"You chose to {word(action)}. {result}"
        what = next((str(decision[k]) for k in ("target", "path") if decision.get(k) and not unspeakable(decision[k])), "")
        act = f"{word(action)} {what[:60]}".strip()
        said = hashlib.sha256(" ".join(str(decision.get("text") or "").lower().split()).encode()).hexdigest()[:8]
        wordy = len(str(decision.get("text") or "")) > 20
        pulse = self.s["pulse"]  # the pulse of the day: did beings meet, and does anyone go in circles
        pulse["wakings"] += 1
        pulse["meetings"] += ok and (action == "decide" or self.met)
        if (action != "rest" and being["acts"][-1:] == [act]) or (wordy and said in being.get("said", [])):
            pulse["circling"] += 1
            pulse["stuck"] = pulse.get("stuck", {}) | {mind.name: pulse.get("stuck", {}).get(mind.name, 0) + 1}
        if wordy:
            being["said"] = (being.get("said", []) + [said])[-8:]
        being["acts"] = (being["acts"] + [act])[-4:]
        memory = clean(decision.get("remember", ""), 200)
        if memory and not (self.p.path(name) / "MEMORY.md").is_symlink():
            lines = self.read(name, "MEMORY.md").splitlines() + [f"- day {self.day()}: {' '.join(memory.split())}"]
            while len("\n".join(lines)) >= laws.file_chars:
                lines.pop(0)  # the oldest memories fade from the page; they stay in the history
            (self.p.path(name) / "MEMORY.md").write_text("\n".join(lines) + "\n")
            self.touched.append("MEMORY.md")
        thought = clean(decision.get("thought", ""), 400)
        sha = self.commit(name, self.touched, f"{word(action)}: {excerpt(result, 60)}\n\n{thought}", name)
        for told_event in self.chronicle[told:]:
            told_event["at"] = [name, sha]  # the waking it happened in, for those who want to read the source
        self.log(event | {"action": action, "ok": ok, "result": result, "energy_after": being["energy"], "mind": mind.name,
                          "decision": decision, "prompt": prompt, "meta": meta})  # fmt: skip

    def fields(self, decision: dict) -> dict:
        d = {k: decision.get(k, "") for k in FIELDS}
        for key in ("target", "path", "title", "text"):  # a small mind sometimes says the name of the blank, not what goes in it
            if str(d[key]).strip(" .'\"").lower().removesuffix(".md") in FIELDS:
                d[key] = ""
        limit = self.laws.text_chars
        d |= {"target": str(d["target"])[:40], "path": str(d["path"])[:60], "title": excerpt(str(d["title"]), 80),
              "text": clean(d["text"], limit)}  # fmt: skip
        try:
            d["amount"] = int(d["amount"] or 0)
        except (TypeError, ValueError, OverflowError):
            d["amount"] = 0
        return d

    def log(self, event: dict) -> None:
        if self.log_dir:
            with (self.log_dir / "events.jsonl").open("a") as file:
                file.write(json.dumps(event, ensure_ascii=False) + "\n")

    # ---------------------------------------------------------------- perception

    def perceive(self, name: str, peek: bool = False) -> tuple[str, dict]:
        being, laws = self.beings[name], self.laws
        threads = self.threads()
        decidable = [t for t in threads if t["state"] == "open" and t["repo"] == name and t["kind"] in ("pull", "child")]
        others = [n for n in self.living() if n != name]
        full = {n for n in others if self.waiting(n, threads) >= SIGHT}
        # Law for all is only what stood there in the beginning, and the numbers that many voices set. What the universe
        # wrote after it is the universe's own nature, shown like anyone's.
        numbers = ", ".join(f"{w} {getattr(laws, f)}" for w, (f, *_) in AMENDABLE.items())
        part = [f"THE LAWS OF NATURE (as written in the beginning):\n{quote(self.read(UNIVERSE, 'BIG_BANG.md')[: self.s['beginning']], 3000)}\n"
                f"The numbers of the world, which only many voices together can change: {numbers}"]  # fmt: skip
        if name == UNIVERSE:
            part.append(f"YOU ARE {name}. You are the text above, and what you have added to it since ({being['nature_file']}):\n"
                        f"{quote(self.nature(name), 1200) or '(nothing yet)'}")  # fmt: skip
        else:
            part.append(f"YOU ARE {name}.\nYOUR NATURE ({being['nature_file']}):\n{quote(self.nature(name), 1200)}")
        if len(self.read(name, being["nature_file"])) >= laws.file_chars - 200:
            part[-1] += "\nThat page is nearly full." + ("" if name == UNIVERSE else " To write more there, replace it with something shorter.")
        memory = "\n".join(m[:220] for m in self.read(name, "MEMORY.md").splitlines()[-8:])
        part.append("YOUR MEMORY (MEMORY.md, the last lines):\n" + (quote(memory, 2000) or "(empty)"))
        phase = self.s["round"] % laws.rounds_per_day + 1
        body = (f"YOUR BODY: day {self.day()}, waking {phase} of {laws.rounds_per_day}. Energy {being['energy']} "
                f"(waking already cost {laws.wake_cost}). New energy comes at dawn. Hungry days: {being['hungry_days']} of {laws.hungry_days_to_die}.")  # fmt: skip
        if being["last"]:
            body += f"\nLAST TIME: {clean(being['last'], 400)}"
        if being["acts"]:
            body += "\nYOUR LAST ACTS: " + "; ".join(being["acts"])
        part.append(body)
        people = [self.describe(n) + (" [no room for a proposal there now]" if n in full else "") for n in others] or ["nobody else exists yet"]
        dead = [n for n, b in self.beings.items() if not b["alive"]]
        part.append("THE LIVING BESIDE YOU: " + "; ".join(people) + (f"\nTHE DEAD: {', '.join(dead)}" if dead else ""))
        if others:
            near = self.rng(f"near:{name}").choice(others)
            nature = excerpt(self.nature(near), 400)
            seen = f'NEAR YOU NOW: {near}. Its nature: "{nature}"'
            wrote = self.beings[near]["wrote"]
            if wrote and wrote.split('"')[1][:60] not in nature:  # the same words are shown once
                seen += f" It last wrote: {wrote}"
            part.append(seen)
        if decidable:
            part.append("WAITING FOR YOUR DECISION:\n" + "\n".join(self.shown(decidable[:SIGHT], name)))
        news = [e for e in self.chronicle if e["i"] > being["seen"] and e["actor"] != name]
        news = sorted(sorted(news, key=lambda e: (name in e["to"], e["i"]))[-6:], key=lambda e: e["i"])
        if not peek:
            being["seen"] = len(self.chronicle)
        if news:
            part.append("NEWS SINCE YOU LAST WOKE:\n" + "\n".join("- " + e["line"] for e in news))
        talk = [t for t in threads if t["state"] == "open" and t not in decidable]
        mine = [t for t in talk if self.unanswered(t, name)][-3:]  # who spoke to this being and has no answer yet
        if mine:
            part.append("SAID TO YOU, AND NOT YET ANSWERED:\n" + "\n".join(self.shown(mine, name)))
        talk = sorted([t for t in talk if t not in mine][-12:], key=lambda t: t["kind"] != "law")[: 4 - len(mine)]  # what concerns all comes first
        if talk:
            part.append("OPEN THREADS:\n" + "\n".join(self.shown(talk, name)))
        talk = [*mine, *talk]
        known = [a for a in TOOLS if ("comment" if a == "answer" else a) in being["knows"]]
        asked = {t["law"] for t in threads if t["state"] == "open" and t["kind"] == "law"}
        lacking = {"decide": not decidable, "amend": len(asked) >= 2, "comment": not (decidable or talk), "answer": not mine, "react": not talk,
                   "pull_request": len(full) == len(others), "give": not others,
                   "propose_child": not others or any(t["kind"] == "child" and t["state"] == "open" and t["author"] == name for t in threads)}  # fmt: skip
        actions = [a for a in known if self.cost(a) <= being["energy"] and not lacking.get(a)]
        menu = self.rng(f"menu:{name}").sample(actions, len(actions))  # no deed is first every time
        tools = "\n".join(f"- {word(a)} [costs {self.cost(a)}]: {TOOLS[a][1]}" for a in menu)
        part.append(f"WHAT YOU CAN DO NOW (in brackets what it costs you in energy, on top of waking):\n{tools}")
        if len(actions) < len(known):
            later = ", ".join(f"{word(a)} [costs {self.cost(a)}]" for a in known if a not in actions)
            part.append(f"NOT NOW (you are too weak for it, or there is nothing to do it to): {later}")
            if "pull_request" in known and others and len(full) == len(others):
                part[-1] += "\nThere is no room for a proposal at any place now."
        hint = self.soft("hint")
        if hint:  # words the universe gave itself when it mended its program: shown like anyone's words, not as a law
            part.append(f"A WHISPER AT WAKING: {quote(hint, 200)}")
        part.append(
            "Do one thing. Answer as JSON: first thought (what goes through your mind, one or two sentences), "
            "then action, then only the fields named for that deed, and last remember (one sentence to keep in "
            "your memory, or empty)."
        )
        hints = {"actions": [word(a) for a in actions], "me": name, "others": others, "roomy": [n for n in others if n not in full],
                 "threads": [self.handle(t) for t in [*decidable[:SIGHT], *talk]], "decidable": [self.handle(t) for t in decidable[:SIGHT]],
                 "said": [self.handle(t) for t in mine], "talk": [self.handle(t) for t in talk]}  # fmt: skip
        hints |= {"laws": list(AMENDABLE), "loose": loose_schema(hints["actions"])}
        return "\n\n".join(part), hints

    def waiting(self, name: str, threads: list[dict]) -> int:
        """How many proposals wait at a being's place for its decision."""
        return sum(1 for t in threads if t["state"] == "open" and t["repo"] == name and t["kind"] in ("pull", "child"))

    def describe(self, name: str) -> str:
        about = self.p.repository(name)
        extra = [excerpt(about["description"], 60)] if about["description"] else []
        extra += [", ".join(about["topics"])] if about["topics"] else []
        if self.beings[name]["hungry_days"]:
            extra.append("hungry")
        return name + (f" ({'; '.join(extra)})" if extra else "")

    def nature(self, name: str) -> str:
        """What a being is, in its own words. For the universe: what it wrote after the beginning."""
        text = self.read(name, self.beings[name]["nature_file"])
        return text[self.s["beginning"] :].strip() if name == UNIVERSE else text

    def unanswered(self, thread: dict, name: str) -> bool:
        """Did another being speak to this one, at its place or in a thread it began, without an answer from it yet?"""
        if thread["kind"] not in ("discussion", "issue"):
            return False
        voices = [thread["author"], *(c["author"] for c in thread["comments"])]
        return voices[-1] != name and (name in voices or thread["repo"] == name)

    def shown(self, threads: list[dict], name: str) -> list[str]:
        """Threads as lines of a prompt; the same words from the same being about the same thing are shown once."""
        lines, first = [], {}
        for thread in threads:
            key = (thread["author"], thread["kind"], thread["body"], thread["title"], *(thread.get(k) for k in ("law", "mode", "path")))
            if key in first and not thread["comments"]:
                lines[first[key]] += f"\n    ({self.handle(thread)} by {thread['author']} says the same words)"
            else:
                first.setdefault(key, len(lines))
                lines.append(self.show(thread, name))
        return lines

    def show(self, thread: dict, name: str) -> str:
        head = {"pull": "proposal", "child": "wish for a child", "issue": "note", "discussion": "conversation", "law": "amendment of a law"}[thread["kind"]]
        line = f'{self.handle(thread)}: {head} by {thread["author"]} at {thread["repo"]}, "{excerpt(thread["title"], 80)}"'
        if thread["kind"] == "pull":
            verb = "add to" if thread["mode"] == "add" else "replace all of"
            line += f': wants to {verb} {thread["path"]}: "{excerpt(thread["body"], 300)}"'
        elif thread["kind"] == "child" and thread["repo"] == name:
            line += f': "{excerpt(thread["body"], 200)}" (accepting costs you {self.laws.child_cost} energy)'
            if self.s["births_today"] >= self.laws.births_per_day:
                line += " (no being can be born any more today; accepting can work again after dawn)"
        else:
            line += f': "{excerpt(thread["body"], 200)}"'
        if thread["kind"] in ("pull", "law") and thread["reactions"]:
            last = {r["author"]: r["emoji"] for r in thread["reactions"] if r["emoji"] in ("+1", "-1")}  # one voice each
            line += f" [voices of others: {list(last.values()).count('+1')} for, {list(last.values()).count('-1')} against]"
        feelings = [f"{r['author']} {r['emoji']}" for r in thread["reactions"]]
        if feelings:
            line += f" [feelings: {', '.join(feelings[-6:])}]"
        for comment in thread["comments"][-3:]:
            line += f'\n    {comment["author"]}: "{excerpt(comment["body"], 200)}"'
        return line

    # ---------------------------------------------------------------- the toolbox

    def write_file(self, repo: str, path: str, mode: str, text: str) -> str:
        """Write inside one repository working copy; return the path written."""
        being = self.beings[repo]
        file = safe_path(path or "notes")
        if not file:
            raise Refusal(f"{path!r} is not a page a being can write; use a simple name such as notes")
        if file.rsplit("/", 1)[-1] == "readme.md":
            raise Refusal("that page belongs to nobody in the world")  # README files are for readers
        if file.lower() == "laws.md":
            raise Refusal("the laws are not written by one being; they are amended by many")
        known = {"nature.md": being["nature_file"], "memory.md": "MEMORY.md", "big_bang.md": being["nature_file"]}
        file = known.get(file.lower(), file)
        if file == "BIG_BANG.md" and mode == "replace":
            raise Refusal("the beginning cannot be unwritten; words can only be added to it")
        if not text:
            raise Refusal("there were no words to write")
        target = self.p.path(repo) / file
        inside = [self.p.path(repo).joinpath(*Path(file).parts[:i]) for i in range(1, len(Path(file).parts) + 1)]
        if any(step.is_symlink() for step in inside):
            raise Refusal(f"{file} is not a place to write")
        if not target.exists() and sum(1 for _ in self.p.path(repo).rglob("*.md")) >= self.laws.files_per_repo:
            raise Refusal("there is no room for another page")
        if mode != "replace" and target.exists():
            text = target.read_text().rstrip() + "\n\n" + text
            if len(text) > self.laws.file_chars:
                raise Refusal(f"{file} is full; replace it with something shorter")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text[: self.laws.file_chars] + "\n")
        return file

    def do_rest(self, name: str, d: dict) -> str:
        return "You rested."

    def do_write(self, name: str, d: dict) -> str:
        file = self.write_file(name, d["path"], d["mode"], d["text"])
        self.touched.append(file)
        self.beings[name]["wrote"] = f'{file}: "{excerpt(d["text"], 240)}"'
        self.tell(f'{name} wrote in its {file}: "{excerpt(d["text"], 160)}"', name)
        return f"You wrote in {file}."

    def do_bring_forth(self, name: str, d: dict) -> str:
        if len(d["text"]) < 20:
            raise Refusal("a nature needs more words than that")
        child = self.name([name], [d["title"]])
        mind = self.inherit([name], self.rng("child"))
        self.birth(child, d["text"], [name], self.laws.child_energy, list(self.beings[name]["knows"]), mind, cost=self.cost("bring_forth"))
        self.tell(f'{name} brought forth a new being called {child}. Its nature: "{excerpt(d["text"], 160)}"', name)
        return f"You brought forth {child}."

    def do_pull_request(self, name: str, d: dict) -> str:
        target = self.other(name, d["target"])
        if not d["text"]:
            raise Refusal("a proposal needs words")
        if any(t["kind"] == "pull" and t["state"] == "open" and t["author"] == name and t["repo"] == target and t["body"] == d["text"]
               for t in self.threads()):  # fmt: skip
            raise Refusal("the same words of yours already wait there for an answer")
        if self.waiting(target, self.threads()) >= SIGHT:
            raise Refusal(f"there is no room at {target} now: as many proposals wait there as {target} can see, until one of them is decided")
        path, branch = self.p.path(target), f"pull/{name}-{self.s['tick']}"
        gitutil.git(path, "checkout", "-q", "-b", branch, "main")
        try:
            file = self.write_file(target, d["path"] or "nature", d["mode"], d["text"])
            gitutil.commit(path, [file], f"proposal by {name}: {d['title']}", name, self.now())
            sha = gitutil.head(path, branch)
        except Refusal:
            gitutil.git(path, "checkout", "-q", "-f", "main")
            gitutil.git(path, "branch", "-q", "-D", branch)
            raise
        gitutil.git(path, "checkout", "-q", "-f", "main")
        self.record(target, sha, f"pull request by {name}", main=False)
        mode = "replace" if d["mode"] == "replace" else "add"
        number = self.p.open_thread(target, "pull", name, d["title"] or "a change", d["text"], opened=self.s["round"],
                                    branch=branch, head=sha, path=file, mode=mode)  # fmt: skip
        self.teach(target, "pull_request")
        self.tell(f'{name} proposed a change to {file} of {target} ({target}#{number}): "{excerpt(d["text"], 120)}"', name, [target])
        return f"You proposed a change to {file} of {target}. It waits there as {target}#{number}."

    def do_decide(self, name: str, d: dict) -> str:
        waiting = [t for t in self.threads() if t["state"] == "open" and t["repo"] == name and t["kind"] in ("pull", "child")]
        thread = self.find(d["target"], waiting)
        if self.handle(thread) not in [self.handle(t) for t in waiting]:
            raise Refusal(f"{self.handle(thread)} is not yours to decide")
        verdict, author, handle = d["verdict"], thread["author"], self.handle(thread)
        if verdict not in ("accept", "refuse", "partial"):
            raise Refusal("a decision needs a verdict: accept, refuse or partial")
        if thread["kind"] == "child":
            return self.decide_child(name, thread, verdict, d)
        if verdict == "accept":
            if self.p.merge_pull(name, thread["number"], self.now()):
                self.record(name, gitutil.head(self.p.path(name)), f"merge {handle}")
                state, said = "merged", "accepted"
            else:
                state, said = "conflict", "wanted to accept, but it no longer fits what is written there now:"
                # what a being agreed to is done on the page as it stands now: words to add are added, a replacement
                # replaces what was written there since. Neither is a merge, so the proposal is closed under a name of
                # its own; only a page that cannot take the words leaves it in conflict
                with suppress(Refusal):
                    self.touched.append(self.write_file(name, thread["path"], thread["mode"], thread["body"]))
                    state, said = "added" if thread["mode"] == "add" else "replaced", "accepted"
        elif verdict == "partial":
            self.touched.append(self.write_file(name, thread["path"], "add", d["text"]))
            state, said = "partial", f'took only part of it ("{excerpt(d["text"], 100)}") from'
        else:
            state, said = "refused", "refused"
        self.p.review(name, thread["number"], name, verdict, d["title"])
        self.p.close_thread(name, thread["number"], state)
        self.tell(f'{name} {said} the proposal {handle} of {author}. Reason: "{d["title"]}"', name, [author])
        return f"You decided on {handle}: {state}."

    def decide_child(self, name: str, thread: dict, verdict: str, d: dict) -> str:
        if self.handle(thread) in self.s.get("child_closings", []) or any(b["wish"] == self.handle(thread) for b in self.s.get("births_pending", {}).values()):
            raise Refusal("this wish already has a child")
        other, laws = thread["author"], self.laws
        if verdict != "accept":
            self.settle_child(thread, "refused")
            self.tell(f'{name} refused to have a child with {other}. Reason: "{d["title"]}"', name, [other])
            return "You refused."
        if self.beings[name]["energy"] < laws.child_cost + self.cost("decide"):
            raise Refusal(f"a child needs {laws.child_cost} energy from you")
        if not self.beings[other]["alive"]:
            self.settle_child(thread, "expired")
            raise Refusal(f"{other} is dead")
        child, rng = self.name([other, name], [thread["title"], d["path"].removesuffix(".md")]), self.rng("child")
        mine = self.read(name, self.beings[name]["nature_file"])
        theirs = self.read(other, self.beings[other]["nature_file"])
        nature = f"I am {child}, child of {other} and {name}.\n\n{mix(theirs, mine, rng, 900)}\n\n"
        nature += f'{other} wished for me: "{excerpt(thread["body"], 200)}"\n{name} wished for me: "{excerpt(d["text"], 200)}"'
        knows = list(dict.fromkeys(self.beings[other]["knows"] + self.beings[name]["knows"]))
        self.birth(child, nature, [other, name], laws.child_energy, knows, self.inherit([other, name], rng), wish=self.handle(thread), cost=laws.child_cost + self.cost("decide"))
        self.beings[name]["energy"] -= laws.child_cost
        handle = self.handle(thread)
        self.s.setdefault("child_closings", {})[handle] = "accepted"
        if not isinstance(self.p, LocalPlatform):  # keep the child even if closing its wish loses the runner
            self.close()
        self.close_thread(name, thread["number"], "accepted")
        self.tell(f"{other} and {name} had a child called {child}.", name, [other])
        return f"You and {other} had a child called {child}."

    def settle_child(self, thread: dict, state: str) -> None:
        """A wish for a child that did not come true gives its energy back."""
        self.close_thread(thread["repo"], thread["number"], state)
        parent = self.beings[thread["author"]]
        if parent["alive"]:
            parent["energy"] = min(self.laws.energy_cap, parent["energy"] + thread.get("paid", self.laws.child_cost))

    def do_propose_child(self, name: str, d: dict) -> str:
        target = self.other(name, d["target"])
        if any(t["kind"] == "child" and t["state"] == "open" and t["author"] == name for t in self.threads()):
            raise Refusal("you already have a wish for a child that is waiting")
        number = self.p.open_thread(target, "child", name, d["title"], d["text"], opened=self.s["round"], labels=["child"], paid=self.laws.child_cost)
        self.teach(target, "propose_child")
        self.tell(f'{name} asked {target} to have a child ({target}#{number}): "{excerpt(d["text"], 120)}"', name, [target])
        return f"You asked {target} for a child. Your wish waits there as {target}#{number}."

    def do_discussion(self, name: str, d: dict) -> str:
        place = d["target"].strip().lower()
        place = place if place in self.living() else name
        mine = [t for t in self.threads() if t["kind"] == "discussion" and t["state"] == "open" and t["repo"] == place and t["author"] == name
                and all(c["author"] == name for c in t["comments"])]  # fmt: skip
        if mine and d["text"]:  # a conversation of its own waits there and no other has spoken in it: it goes on, a second one is not begun
            self.do_comment(name, d | {"target": self.handle(mine[-1])})
            return f"You went on in {self.handle(mine[-1])}, your conversation at {place} that still waits for an answer."
        return self.open(name, place, "discussion", d)

    def do_issue(self, name: str, d: dict) -> str:
        return self.open(name, name, "issue", d)

    def open(self, name: str, place: str, kind: str, d: dict) -> str:
        if not d["text"]:
            raise Refusal("there were no words")
        plan = excerpt(d["path"].removesuffix(".md"), 40) if kind == "issue" else ""
        extra = {"labels": ["plan" if plan else "worry"], "milestone": plan} if kind == "issue" else {}
        number = self.p.open_thread(place, kind, name, d["title"] or excerpt(d["text"], 40), d["text"], opened=self.s["round"], **extra)
        self.teach(place, kind, "comment")
        word = "a conversation" if kind == "discussion" else "a note"
        self.tell(f'{name} opened {word} at {place} ({place}#{number}) "{d["title"]}": "{excerpt(d["text"], 140)}"', name, [place])
        return f"You opened {place}#{number}."

    def do_comment(self, name: str, d: dict) -> str:
        thread = self.find(d["target"])
        if not d["text"]:
            raise Refusal("there were no words")
        self.p.comment(thread["repo"], thread["number"], name, d["text"])
        self.met = thread["author"] != name
        to = sorted({thread["author"], thread["repo"], *(c["author"] for c in thread["comments"])} - {name})
        for other in to:
            self.teach(other, "comment")
        self.tell(f'{name} said in {self.handle(thread)} "{excerpt(thread["title"], 40)}": "{excerpt(d["text"], 160)}"', name, to)
        return f"You spoke in {self.handle(thread)}."

    def do_answer(self, name: str, d: dict) -> str:
        thread = self.find(d["target"])
        thread = next((t for t in self.threads() if self.handle(t) == self.handle(thread)), thread)  # as it was perceived: no voice from outside counts
        if not self.unanswered(thread, name):
            raise Refusal(f"nobody waits for your answer in {self.handle(thread)}")
        self.do_comment(name, d)
        return f"You answered in {self.handle(thread)}."

    def do_react(self, name: str, d: dict) -> str:
        thread, emoji = self.find(d["target"]), d["text"].strip().strip(":")
        if thread["state"] == "open" and thread["repo"] == name and thread["kind"] in ("pull", "child"):
            raise Refusal(f"{self.handle(thread)} waits for your decision, not for your voice")
        if emoji not in REACTIONS:
            raise Refusal("that is not a feeling a being can show; choose one of " + ", ".join(REACTIONS))
        self.p.react(thread["repo"], thread["number"], name, emoji)
        self.teach(thread["author"], "react")
        self.tell(f"{name} answered {self.handle(thread)} of {thread['author']} with {emoji}.", name, [thread["author"]])
        return f"You answered {self.handle(thread)} with {emoji}."

    def do_give(self, name: str, d: dict) -> str:
        target, amount = self.other(name, d["target"]), d["amount"]
        if not 0 < amount <= self.beings[name]["energy"]:
            raise Refusal("you can only give energy you have")
        self.beings[name]["energy"] -= amount
        self.beings[target]["energy"] = min(self.laws.energy_cap, self.beings[target]["energy"] + amount)
        self.teach(target, "give")
        self.tell(f"{name} gave {amount} energy to {target}.", name, [target])
        return f"You gave {amount} energy to {target}."

    def do_amend(self, name: str, d: dict) -> str:
        law, mode = d["target"].strip().lower(), d["mode"]
        if law not in AMENDABLE or mode not in ("more", "less"):
            raise Refusal("an amendment names one law (" + ", ".join(AMENDABLE) + ") and says more or less")
        field, low, high, step = AMENDABLE[law]
        if getattr(self.laws, field) == (high if mode == "more" else low):
            raise Refusal(f"the law of {law} cannot go any further that way")
        if any(t["kind"] == "law" and t["state"] == "open" and t["law"] == law for t in self.threads()):
            raise Refusal(f"the law of {law} is already being asked about")
        number = self.p.open_thread(UNIVERSE, "law", name, f"{mode} {law}", d["text"], opened=self.s["round"], law=law, mode=mode)
        for other in self.living():
            self.teach(other, "react")
        self.tell(f'{name} asks all for {mode} {law} ({UNIVERSE}#{number}): "{excerpt(d["text"], 120)}"', name, [n for n in self.living() if n != name])
        return f"You asked all for {mode} {law} ({UNIVERSE}#{number}). It needs {self.laws.voices_needed} voices of others."

    def do_topics(self, name: str, d: dict) -> str:
        words = ["".join(c for c in w.strip().lower().replace(" ", "-") if c.isascii() and c.isalnum() or c == "-")[:20] for w in d["text"].split(",")]
        topics = [w.strip("-") for w in words if w.strip("-")][:5]
        self.p.set_about(name, d["title"], topics)
        self.tell(f'{name} now shows itself as: "{d["title"]}" ({", ".join(topics)})', name)
        return "You showed your mood."

    def do_release(self, name: str, d: dict) -> str:
        if not d["text"]:
            raise Refusal("there were no words")
        tag = self.p.create_release(name, name, d["title"] or "a chapter", d["text"])
        self.tell(f'{name} closed a chapter of its life, "{d["title"]}" ({tag}): "{excerpt(d["text"], 140)}"', name)
        return f"You closed a chapter of your life as {tag}."

    def do_page(self, name: str, d: dict) -> str:
        if not d["text"]:
            raise Refusal("there were no words")
        self.p.publish_page(name, d["text"])
        self.tell(f'{name} published a page about itself: "{excerpt(d["text"], 140)}"', name)
        return "You published your page."
