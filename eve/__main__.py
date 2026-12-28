"""Command line: bang, begin, run, watch, intervene."""

import argparse
import os
import time
import warnings
from pathlib import Path

from . import chronicle, gitutil
from .gitutil import TICK
from .laws import PROFILE, UNIVERSE, Laws
from .mind import RandomMind, ServerMind
from .platform import LocalPlatform, Platform
from .world import World, bang, rehearse, watch


def connect(root: Path, me: str) -> Platform:
    """The local platform, or with the key in the environment the hosted one. The key is read here and nowhere else."""
    key = os.environ.pop("EVE_KEY", "")
    if not key:
        if os.environ.get("EVE_ACCOUNT"):  # a host was meant: a world on this disk alone would pass for it and be lost
            raise SystemExit("EVE_ACCOUNT is set but there is no EVE_KEY")
        return LocalPlatform(root, me)
    from .github import GitHubPlatform

    return GitHubPlatform(root, os.environ["EVE_ACCOUNT"], key, os.environ.get("EVE_API", "https://api.github.com"), os.environ.get("EVE_OWNER", "user"),
                          private=os.environ.get("EVE_PRIVATE") == "1")  # fmt: skip


def create(platform: Platform, args) -> None:
    fields = Laws.__dataclass_fields__
    given = dict(item.split("=", 1) for item in args.set)
    casts = {"int": int, "float": float, "bool": lambda v: v.lower() in ("1", "true", "yes")}
    laws = Laws(**{k: casts[getattr(fields[k].type, "__name__", fields[k].type)](v) for k, v in given.items()})
    bang(platform, laws, args.big_bang.read_text(), args.mind)


def week(platform: Platform, world: World) -> None:
    """Once in seven days the universe's repository gets a tag, so that a host which stops what lies still sees it move."""
    path, tag = platform.path(UNIVERSE), f"week-{world.day() // 7}"
    if not gitutil.git(path, "tag", "-l", tag):
        gitutil.git(path, "tag", tag)
        platform.sync(UNIVERSE)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="eve")
    parser.add_argument("--me", default=TICK, help="the identity the tick acts under on this platform")
    parser.add_argument("--root", type=Path, default=os.environ.get("EVE_ROOT"), required="EVE_ROOT" not in os.environ)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("bang", "create a universe"), ("begin", "create the universe unless it is there already (the first run on a host)")):
        b = sub.add_parser(name, help=text)
        b.add_argument("--big-bang", type=Path, default=Path(__file__).parent.parent / "BIG_BANG.md")
        b.add_argument("--set", action="append", default=[], metavar="LAW=VALUE", help="a constant of nature, e.g. seed=3")
        b.add_argument("--mind", default="random", help="name of the mind the universe itself thinks with")
    r = sub.add_parser("run", help="let time pass")
    r.add_argument("--rounds", type=int, default=1)
    r.add_argument("--until-tick", type=int, default=0, help="stop once this many wakings have happened")
    r.add_argument("--mind", action="append", default=[], metavar="NAME[=URL]",
                   help="a reachable mind: 'random', 'frugal', or NAME=URL of an OpenAI-compatible server; repeatable")
    r.add_argument("--due", action="store_true", help="wake only those whose turn has come by the real clock, then stop")
    r.add_argument("--clear-mind", action="append", default=[], metavar="NAME=URL",
                   help="a stronger mind for clear moments; repeatable, tried in order, the next one when one does not answer")
    r.add_argument("--temperature", type=float, default=0.8)
    i = sub.add_parser("intervene", help="the one sanctioned door for operators")
    i.add_argument("--target", required=True, choices=["universe", "world"])
    i.add_argument("--path", required=True)
    i.add_argument("--file", type=Path, required=True, help="the new content of the file")
    i.add_argument("--reason", required=True)
    w = sub.add_parser("watch", help="walter from outside: fail if time has stopped")
    w.add_argument("--max-age-hours", type=float, default=24)
    c = sub.add_parser("chronicle", help="write the story so far as a static site")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--base-url", default=None, help="web address of the account, to link commits and threads")
    h = sub.add_parser("rehearse", help="try a rewritten soft function on a copy of a universe (used by the universe itself)")
    h.add_argument("function")
    h.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    platform = connect(args.root, args.me)
    if args.command == "bang":
        create(platform, args)
    elif args.command == "begin":
        # Only a clear answer begins a world: the host was asked and has no ledger. An answer that fails is an error, never a beginning.
        if (platform.path(PROFILE) / "ledger" / "state.json").exists():
            print("The world is there already.")
        elif not isinstance(platform, LocalPlatform) and platform.holds(PROFILE, "ledger/state.json"):
            raise SystemExit("The host holds a ledger that this run cannot see: nothing begins.")  # asked for the file itself: no list and no copy is a witness
        else:
            create(platform, args)
            print("Big bang.")
    elif args.command == "chronicle":
        print(len(chronicle.build(World(platform, None), args.out, args.base_url)), "files")
    elif args.command == "rehearse":
        raise SystemExit(rehearse(platform, args.function, args.file.read_text()))
    elif args.command == "watch":
        raise SystemExit(watch(platform, args.max_age_hours))
    elif args.command == "intervene":
        World(platform, None).intervene(args.target, args.path, args.file.read_text(), args.reason)
    else:
        def mind(spec):
            name, _, url = spec.partition("=")
            if url:
                return ServerMind(url, name, temperature=args.temperature)
            return RandomMind(name, rest=0.7 if name == "frugal" else 0.0)

        minds = {m.name: m for m in map(mind, args.mind or ["random"])}
        clear = [mind(spec) for spec in args.clear_mind]
        log = args.root / "log"
        log.mkdir(parents=True, exist_ok=True)
        raised, waits = 0, False
        for _ in range(args.rounds):
            world = World(platform, minds, clear, log)
            if args.until_tick and world.s["tick"] >= args.until_tick:
                break
            world.round(time.time() if args.due else None)
            raised, waits = raised + world.raised, bool(world.missing)
        if not waits:  # a round that waits for the host leaves the sign of the week to a later run
            week(platform, World(platform, None))
        raise SystemExit(1 if raised else 0)  # an alarm makes the run fail visibly


def where(error: BaseException) -> str:
    """The last place in this program an error passed through: a file of ours and a line, never a path or a word of the error."""
    here, found = Path(__file__).parent, "nowhere"
    trace = error.__traceback__
    while trace:
        file = Path(trace.tb_frame.f_code.co_filename)
        if file.parent == here:
            found = f"{file.name}:{trace.tb_lineno}"
        trace = trace.tb_next
    return found


if __name__ == "__main__":
    warnings.simplefilter("ignore")  # the log of a run is public: nothing may reach it but what this program says itself
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        # never the error's own text: it may hold words of the host, of git or of the machine
        raise SystemExit(f"The run broke: {type(error).__name__} at {where(error)}.") from None
