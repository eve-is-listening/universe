"""The soft part of the program: three small functions the universe may rewrite when nothing else helps.

Everything else is the protected core. A rewritten function is never imported and never runs in the process of the tick:
it is kept as text in the ledger, read by the core, checked leaf by leaf against a short list of what a soft function
may contain (no import, no name or attribute that starts with an underscore, only a few harmless calls), run with next
to no builtins in a child process that holds no key, and its answer is checked again before the world uses it.
When any of that fails, the function below is used instead.
"""

import ast
import ctypes
import hashlib
import inspect
import json
import random
import resource
import signal
import subprocess
import sys
from pathlib import Path

from .text import clean, unspeakable

# ---------------------------------------------------------------- the functions as the world began with them


def share(budget, weights):
    """Divide the light of a day among the living. weights: name to a number near 1. Answer: name to whole energy."""
    total = sum(weights.values())
    exact = {name: budget * weights[name] / total for name in weights}
    out = {name: int(exact[name]) for name in weights}
    left = budget - sum(out.values())
    for name in sorted(weights, key=lambda name: exact[name] - out[name], reverse=True)[:left]:
        out[name] = out[name] + 1
    return out


def omens(rolls, unrest, strength):
    """What chance brings at dawn. rolls: three numbers between 0 and 1. unrest: 0 in a lively world, up to 4 in a still one.

    Answer: arrive (does a stranger come), light (factor on the light of the day), echo (does a line of the past return).
    """
    often = (1 + unrest) * strength
    edge = min(0.45, 0.15 * often)
    light = 1.0
    if rolls[1] < edge:
        light = (3 + unrest) / 2
    elif rolls[1] < 2 * edge:
        light = 2 / (4 + unrest)
    return {"arrive": rolls[0] < 0.15 * often, "light": light, "echo": rolls[2] < 0.2 * often}


def hint():
    """One line that comes to every being as it wakes, or nothing. It is shown as a quoted whisper, never as a law."""
    return ""


BORN = {"share": share, "omens": omens, "hint": hint}

# ---------------------------------------------------------------- what an answer must look like, and inputs to try it on


def _share_ok(out, budget, weights):
    least = budget // (10 * len(weights))  # nobody is left with less than a tenth of an even share
    return (isinstance(out, dict) and set(out) == set(weights) and all(type(v) is int and v >= least for v in out.values())
            and sum(out.values()) <= budget)  # fmt: skip


def _omens_ok(out, rolls, unrest, strength):
    return (isinstance(out, dict) and set(out) == {"arrive", "light", "echo"} and type(out["arrive"]) is bool
            and type(out["echo"]) is bool and type(out["light"]) in (int, float) and 0.25 <= out["light"] <= 3.5)  # fmt: skip


def _hint_ok(out):
    # one short line that could be a being's own words: the same filter, no exception
    return isinstance(out, str) and len(out) <= 200 and "\n" not in out and out == clean(out, 200) and not unspeakable(out)


SOUND = {"share": _share_ok, "omens": _omens_ok, "hint": _hint_ok}


def samples(name: str, rng: random.Random) -> list[tuple]:
    if name == "share":
        return [(rng.choice([0, 1, 30, 120, 400, 600]), {f"b{i}": 1 + 0.8 * (2 * rng.random() - 1) for i in range(rng.randint(1, 40))})
                for _ in range(200)]  # fmt: skip
    if name == "omens":
        return [([rng.random(), rng.random(), rng.random()], rng.randint(0, 4), rng.choice([0.5, 1.0, 3.0])) for _ in range(200)]
    return [()]


# ---------------------------------------------------------------- the check of a rewritten function

NODES = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.Assign, ast.AugAssign, ast.For, ast.If, ast.Expr,
    ast.Pass, ast.Break, ast.Continue, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare, ast.IfExp, ast.Call, ast.keyword,
    ast.Constant, ast.Name, ast.Load, ast.Store, ast.List, ast.Tuple, ast.Dict, ast.Subscript, ast.Slice,
    ast.Lambda, ast.ListComp, ast.DictComp, ast.GeneratorExp, ast.comprehension, ast.Attribute, ast.JoinedStr, ast.FormattedValue,
    ast.And, ast.Or, ast.Not, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.USub, ast.UAdd,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Is, ast.IsNot,
)  # fmt: skip
# keys and items keep the order of insertion. Subtracting two such views still gives a set: a known limit, taken as it is.
ATTRIBUTES = {"get", "items", "keys", "values", "append", "join", "split", "strip", "lower", "upper", "startswith", "endswith", "count"}
CALLS = {"len": len, "min": min, "max": max, "sum": sum, "sorted": sorted, "int": int, "float": float, "str": str, "bool": bool,
         "round": round, "abs": abs, "any": any, "all": all, "range": range, "enumerate": enumerate, "zip": zip, "list": list,
         "dict": dict, "tuple": tuple}  # fmt: skip
LIMIT = 4000  # characters of one rewritten function


def refuse(name: str, source: object) -> str | None:
    """Why this text cannot be the soft function `name`, or None. The reason is one of a few fixed sentences."""
    if name not in BORN:
        return "it names something that is not a soft function"
    if not isinstance(source, str) or not source.strip() or len(source) > LIMIT:
        return "it is empty or too long"
    try:
        source.encode()
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return "it is not a program"
    born = ast.parse(inspect.getsource(BORN[name])).body[0]
    body = tree.body
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef) or body[0].name != name:
        return "it is not exactly one function of that name"
    args = body[0].args
    if body[0].decorator_list or body[0].returns or args.defaults or args.kw_defaults or args.vararg or args.kwarg or args.kwonlyargs \
            or args.posonlyargs or [a.arg for a in args.args] != [a.arg for a in born.args.args] or any(a.annotation for a in args.args):  # fmt: skip
        return "it does not take what the function takes"
    for node in ast.walk(tree):
        if not isinstance(node, NODES):
            return "it holds something a soft function may not hold"
        if isinstance(node, ast.FunctionDef) and node is not body[0]:
            return "it holds something a soft function may not hold"
        if isinstance(node, ast.Name) and (node.id.startswith("_") or node.id in ("set", "frozenset") or (isinstance(node.ctx, ast.Store) and node.id in CALLS)):
            return "it reaches for a name it may not have"
        if isinstance(node, ast.arg | ast.keyword) and node.arg and (node.arg.startswith("_") or (isinstance(node, ast.arg) and (node.arg in CALLS or node.arg in ("set", "frozenset")))):
            return "it reaches for a name it may not have"
        if isinstance(node, ast.Attribute) and node.attr not in ATTRIBUTES:
            return "it reaches for a name it may not have"
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Attribute) or (isinstance(node.func, ast.Name) and node.func.id in CALLS)):
            return "it calls something it may not call"
        if isinstance(node, ast.Call) and any(k.arg is None for k in node.keywords):
            return "it calls something it may not call"
        if isinstance(node, ast.Constant) and (type(node.value) not in (int, float, str, bool, type(None)) or
                                               (type(node.value) in (int, float) and abs(node.value) > 10000)):  # fmt: skip
            return "it holds a number or a thing that is too large"
    return None


class Broke(Exception):
    """A rewritten function could not be used: refused, crashed, too slow, or its answer was not sound."""


def run(name: str, source: str | None, args: tuple, seconds: int = 2):
    """The answer of the soft function `name`: of the rewritten text when one is given and holds, else Broke is raised."""
    return BORN[name](*args) if source is None else answers(name, source, [args], seconds)[0]


def netless() -> list[str]:
    """A prefix that takes the network away from a child, where the machine allows it without extra rights; else nothing."""
    global _NETLESS
    if _NETLESS is None:
        try:
            ok = subprocess.run(["unshare", "-r", "-n", "true"], capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        _NETLESS = ["unshare", "-r", "-n"] if ok else []
    return _NETLESS


_NETLESS: list[str] | None = None


def answers(name: str, source: str, many: list[tuple], seconds: int = 2) -> list:
    """The answers of a rewritten function to each of `many` inputs. It never runs in the process of the tick.

    It runs in a child that inherits no environment (no key), may not fork, has a limit on time, memory and the
    length of its answer, and has no network where the machine lets an ordinary process give it up. Only plain data goes in and comes out, and every answer is checked here before the world uses it.
    """
    why = refuse(name, source)
    if why:
        raise Broke(why)
    try:
        seal()
        done = subprocess.run([*netless(), sys.executable, "-I", "-c", CHILD, str(Path(__file__).parent.parent), str(seconds)],
                              input=json.dumps([name, source, many]), env={}, capture_output=True, text=True, timeout=seconds + 10)  # fmt: skip
        out = json.loads(done.stdout) if done.returncode == 0 and len(done.stdout) <= ANSWER else None
    except subprocess.TimeoutExpired:
        raise Broke("it took too long") from None
    except (OSError, ValueError, RecursionError, MemoryError):
        raise Broke("it failed") from None
    if done.returncode in (-signal.SIGXCPU, -signal.SIGKILL):
        raise Broke("it took too long")
    if done.returncode or not isinstance(out, dict) or "error" in out:
        # the reason becomes public, and the word comes from the process the candidate ran in: only a known name passes
        raise Broke(f"it failed ({out['error'] if out['error'] in FAILURES else 'error'})" if isinstance(out, dict) and isinstance(out.get("error"), str) else "it failed")
    got = out.get("answers")
    if not isinstance(got, list) or len(got) != len(many) or not all(SOUND[name](a, *args) for a, args in zip(got, many, strict=True)):
        raise Broke("its answer was not sound")
    return got


# The engine is found after the standard library, so that no file beside it can stand in for a module the child loads.
CHILD = "import sys; sys.path.append(sys.argv[1]); from eve.soft import child; child()"
FAILURES = ("no_cage", "ArithmeticError", "AssertionError", "AttributeError", "IndexError", "KeyError", "LookupError", "MemoryError", "NameError",
            "OverflowError", "RecursionError", "RuntimeError", "TypeError", "UnboundLocalError", "ValueError", "ZeroDivisionError")  # fmt: skip
ANSWER = 200_000  # characters of all answers of one run; more is a failure, and the parent never builds it


def seal() -> None:
    """Keep other processes of the same user from reading this one's memory and first environment, where a key may be."""
    try:
        ctypes.CDLL(None).prctl(4, 0)  # PR_SET_DUMPABLE off: /proc/<this>/environ and mem are closed to the child
    except (OSError, AttributeError):
        pass


def cage() -> int:
    """Give up every file and every TCP connection for the rest of this process, with Landlock, which asks no extra rights.

    Answers the version of Landlock that the kernel offers, 0 where it offers none. From version 4 on, connecting and
    listening over TCP is given up as well; other kinds of network are not covered by it.
    """
    try:
        call = ctypes.CDLL(None, use_errno=True).syscall
        version = call(444, None, 0, 1)  # landlock_create_ruleset: which version is there
        if version < 1:
            return 0
        files = (1 << (13 + (version >= 2) + (version >= 3) + (version >= 5))) - 1  # every right over files this version knows
        rules = (ctypes.c_uint64 * 3)(files, 3 if version >= 4 else 0, 3 if version >= 6 else 0)
        ruleset = call(444, ctypes.byref(rules), 8 * (1 + (version >= 4) + (version >= 6)), 0)
        ctypes.CDLL(None).prctl(38, 1, 0, 0, 0)  # PR_SET_NO_NEW_PRIVS, which Landlock asks for
        if ruleset < 0 or call(446, ruleset, 0):  # landlock_restrict_self, with a ruleset that allows nothing
            return 0
        return version
    except (OSError, AttributeError):
        return 0


def caged() -> int:
    """Whether a child on this machine really loses its files: the version of Landlock, or 0. Asked of a child."""
    probe = "import sys; sys.path.append(sys.argv[1]); from eve.soft import cage; v = cage()\ntry:\n    open('/etc/passwd')\n    print(0)\nexcept OSError:\n    print(v)"
    try:
        done = subprocess.run([sys.executable, "-I", "-c", probe, str(Path(__file__).parent.parent)], env={}, capture_output=True, text=True, timeout=20)
        return int(done.stdout or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def child() -> None:
    """The other side of `answers`: no key, no fork, little time, little memory, a short answer as JSON.

    The child must give up every file with Landlock before the text runs, and TCP where the kernel supports it.
    Without a cage no candidate runs: the caller keeps the original function and reports why.
    """
    seconds = int(sys.argv[2])
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 2**20, 512 * 2**20))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
    name, source, many = json.loads(sys.stdin.read())
    try:
        if refuse(name, source):
            raise ValueError
        if not cage():  # after the check, which reads the engine's own text, and before the candidate's first line
            print(json.dumps({"error": "no_cage"}))
            return
        space: dict = {"__builtins__": dict(CALLS)}
        exec(compile(source, f"<soft {name}>", "exec"), space)  # noqa: S102 - checked leaf by leaf, and this process holds nothing
        answer = json.dumps({"answers": [space[name](*args) for args in many]})
        if len(answer) > ANSWER:
            raise OverflowError
    except Exception as error:  # noqa: BLE001
        answer = json.dumps({"error": type(error).__name__})
    print(answer)


def deeds(name: str, source: str | None) -> str:
    """What a soft function does on the sample inputs, as one mark; of the born one when no text is given. Two texts that look different and do the same have the same mark."""
    many = samples(name, random.Random(name))
    got = [BORN[name](*args) for args in many] if source is None else answers(name, source, many, 5)
    return hashlib.sha256(json.dumps(got, sort_keys=True).encode()).hexdigest()


def proof(name: str, source: str) -> str | None:
    """Try a rewritten function on many inputs. Why it fails, or None."""
    try:
        answers(name, source, samples(name, random.Random(name)), 5)
    except Broke as broke:
        return str(broke)
    return None
