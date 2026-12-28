"""The chronicle of a universe as a static site, so a reader can follow the whole story in one place.

It is physics, not a being: assembled from the ledger and the beings' own words, never narrated or
interpreted. The same ledger gives the same bytes. Every word that came from a being or from the ledger
is escaped where it is written out, and links are built only from names and hashes that pass a check.
"""

import html
import re
import time
from pathlib import Path

NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
SHA = re.compile(r"[0-9a-f]{7,40}")
REF = re.compile(r"(?<![\w-])([a-z][a-z0-9-]{0,30})#(\d{1,6})(?!\d)")
AGE = re.compile(r"After a long silence a new age begins, the age (\d+)\.")
KIND = {"pull": "pull request", "child": "wish for a child", "issue": "note", "discussion": "conversation"}
ROUTE = {"pull": "pull", "discussion": "discussions"}  # everything else is an issue on the platform
NAV = [("index.html", "Now"), ("timeline.html", "Timeline"), ("family.html", "Family"), ("threads.html", "Threads"), ("feed.xml", "Feed")]

CSS = """:root { color-scheme: light dark; --fg: #1b1b1b; --bg: #fdfdfb; --dim: #6a6a6a; --line: #ddd; --link: #1a55a8; }
@media (prefers-color-scheme: dark) { :root { --fg: #e6e6e6; --bg: #151515; --dim: #9a9a9a; --line: #333; --link: #8ab4f8; } }
body { margin: 0; color: var(--fg); background: var(--bg); font: 16px/1.5 system-ui, sans-serif; }
nav, main { max-width: 46rem; margin: 0 auto; padding: 0.75rem 1rem; }
nav { border-bottom: 1px solid var(--line); }
nav a { margin-right: 1rem; }
a { color: var(--link); }
h1 { font-size: 1.5rem; }
h2 { font-size: 1.15rem; margin-top: 2rem; }
ol, ul { padding-left: 1.25rem; }
li { margin: 0.25rem 0; overflow-wrap: anywhere; }
.dim, .at { color: var(--dim); font-size: 0.9em; }
.dead > .who { color: var(--dim); }
pre, blockquote { white-space: pre-wrap; overflow-wrap: anywhere; margin: 0.5rem 0; padding: 0.5rem 0.75rem;
  border-left: 3px solid var(--line); font: inherit; }
section { border-top: 1px solid var(--line); }
"""


def esc(text) -> str:
    return html.escape(str(text), quote=True)


def ok(pattern: re.Pattern, text) -> bool:
    return isinstance(text, str) and pattern.fullmatch(text) is not None


class Site:
    def __init__(self, world, base_url: str | None):
        self.w, self.base = world, base_url.rstrip("/") if base_url else None
        self.rpd = world.laws.rounds_per_day
        self.threads = sorted(world.threads(), key=lambda t: (t.get("opened", 0), t["repo"], t["number"]))
        self.anchors = {f"{t['repo']}#{t['number']}": f"{t['repo']}-{int(t['number'])}" for t in self.threads if ok(NAME, t["repo"])}
        self.pages = sorted(n for n in world.beings if ok(NAME, n))
        self.days = {self.day(e["round"]) for e in world.chronicle}

    def day(self, round_) -> int:
        return int(round_) // self.rpd

    def stamp(self, round_) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((self.w.laws.epoch or self.w.s["began"]) + int(round_) * (86400 // self.rpd)))

    def who(self, name, up="") -> str:
        return f'<a class="who" href="{up}being/{name}.html">{name}</a>' if name in self.pages else f'<span class="who">{esc(name)}</span>'

    def daylink(self, day: int, up="") -> str:
        return f'<a href="{up}timeline.html#day-{day}">day {day}</a>' if day in self.days else f"day {day}"

    def commit(self, at) -> str:
        repo, sha = (at + ["", ""])[:2] if isinstance(at, list) else ("", "")
        label = esc(f"{repo}@{str(sha)[:7]}")
        if self.base and ok(NAME, repo) and ok(SHA, sha):
            return f'<a href="{esc(self.base)}/{repo}/commit/{sha}">{label}</a>'
        return label

    def outside(self, thread) -> str:
        """The thread on the hosting platform, if the site knows where that is."""
        if not (self.base and ok(NAME, thread["repo"])):
            return ""
        number = int(thread["number"]) % 100000  # a discussion is counted from 100000 on by the platform behind the site
        return f' <a href="{esc(self.base)}/{thread["repo"]}/{ROUTE.get(thread["kind"], "issues")}/{number}">at its source</a>'

    def line(self, text, up="") -> str:
        """A line of the chronicle, escaped, with thread references turned into links to the threads page."""

        def link(m: re.Match) -> str:
            anchor = self.anchors.get(f"{m[1]}#{m[2]}")
            return f'<a href="{up}threads.html#{anchor}">{m[0]}</a>' if anchor else m[0]

        return REF.sub(link, esc(text))

    def event(self, e: dict, up="", day=True) -> str:
        when = self.daylink(self.day(e["round"]), up) + ": " if day else ""
        at = f' <span class="at">{self.commit(e["at"])}</span>' if e.get("at") else ""
        return f"<li>{when}{self.line(e['line'], up)}{at}</li>"

    def page(self, title: str, body: list[str], up="") -> str:
        nav = " ".join(f'<a href="{up}{href}">{label}</a>' for href, label in NAV)
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; img-src 'none'">
<title>{esc(title)}</title>
<link rel="stylesheet" href="{up}style.css">
<link rel="alternate" type="application/atom+xml" title="Major events" href="{up}feed.xml">
</head>
<body>
<nav>{nav}</nav>
<main>
<h1>{esc(title)}</h1>
{chr(10).join(body)}
</main>
</body>
</html>
"""


def index(site: Site) -> str:
    w, s = site.w, site.w.s
    dead = [n for n, b in w.beings.items() if not b["alive"]]
    body = [
        "<p>Every repository here is a being: the universe, a world and the persons who live in it, who wake, act, change each other,"
        " have children and die, and nobody steers them. This chronicle is put together from their record and their own words alone.</p>",
        "<ul>",
        f"<li>Age: {w.day()} days ({s['round']} rounds, {s['tick']} wakings), in the age {esc(s['age'])}</li>",
        f"<li>Population: {len(w.living())} living, {len(dead)} dead</li>",
        f"<li>Interventions by the operators: {len(w.interventions)}</li>",
        f"<li>Alarms of the warden: {len(s['alarms'])}</li>",
        "</ul>",
        "<h2>Lately</h2>",
        "<ol reversed>" + "".join(site.event(e) for e in reversed(w.chronicle[-15:])) + "</ol>"
        if w.chronicle
        else "<p>Nothing has happened yet.</p>",
        '<h2 id="interventions">Interventions</h2>',
    ]
    rows = [f"<li>{esc(i.get('time', ''))}, {site.daylink(site.day(i.get('round', 0)))}, {site.commit([i.get('repo'), i.get('sha')])}: "
            f"{esc(i.get('kind'))}, reason: {esc(i.get('reason') or 'none given')}</li>" for i in w.interventions]  # fmt: skip
    body.append("<ol>" + "".join(rows) + "</ol>" if rows else "<p>None. Nobody has touched this world from outside.</p>")
    body.append('<h2 id="alarms">Alarms</h2>')
    rows = [f"<li>{esc(a.get('time', ''))}, {site.daylink(site.day(a.get('round', 0)))}: {esc(a.get('what'))}</li>" for a in s["alarms"][-20:]]
    body.append("<ol>" + "".join(rows) + "</ol>" if rows else "<p>None. Time has always passed.</p>")
    return site.page("The chronicle of a universe", body)


def timeline(site: Site) -> str:
    days: dict[int, list[dict]] = {}
    for e in site.w.chronicle:
        days.setdefault(site.day(e["round"]), []).append(e)
    body = ["<p>Every event of the chronicle, newest day first, with the commit of the waking it happened in.</p>"]
    for day in sorted(days, reverse=True):
        body.append(f'<section id="day-{day}"><h2>Day {day}</h2><ol>' + "".join(site.event(e, day=False) for e in days[day]) + "</ol></section>")
    return site.page("Timeline", body)


def family(site: Site) -> str:
    beings = site.w.beings
    order = sorted(beings, key=lambda n: (beings[n]["born"], n))
    kids: dict[str, list[str]] = {}
    for name in order:
        parents = [p for p in beings[name]["parents"] if p in beings]
        kids.setdefault(parents[0] if parents else "", []).append(name)

    def tree(name: str) -> str:
        b = beings[name]
        bits = [f"born day {site.day(b['born'])}"] + [f"with {site.who(p)}" for p in b["parents"][1:]]
        if not b["alive"]:
            bits.append(f"&#8224; died day {site.day(b.get('died', b['born']))}")
        below = "".join(tree(k) for k in kids.get(name, []))
        mark = "" if b["alive"] else ' class="dead"'
        return f'<li{mark}>{site.who(name)} <span class="dim">{", ".join(bits)}</span>' + (
            f"<ul>{below}</ul>" if below else "") + "</li>"  # fmt: skip

    body = ["<p>Who came from whom. A child of two appears under its first parent. The dead are marked &#8224;.</p>"]
    body.append("<ul>" + "".join(tree(n) for n in kids.get("", [])) + "</ul>")
    return site.page("Family", body)


def being(site: Site, name: str) -> str:
    w, b, up = site.w, site.w.beings[name], "../"
    children = [n for n in sorted(w.beings, key=lambda n: (w.beings[n]["born"], n)) if name in w.beings[n]["parents"]]
    events = [e for e in w.chronicle if e["actor"] == name or name in e["to"]]
    said: dict[str, int] = {}
    heard: dict[str, int] = {}
    for e in events:
        if e["actor"] == name:
            for other in e["to"]:
                if other != name:
                    said[other] = said.get(other, 0) + 1
        elif e["actor"]:
            heard[e["actor"]] = heard.get(e["actor"], 0) + 1

    def ranked(counts: dict[str, int]) -> str:
        return ", ".join(f"{site.who(n, up)} ({c})" for n, c in sorted(counts.items(), key=lambda x: (-x[1], x[0]))) or "nobody"

    def names(items: list[str]) -> str:
        return ", ".join(site.who(n, up) for n in items) or "none"

    life = [f"<li>Born on {site.daylink(site.day(b['born']), up)}, from {names(b['parents']) if b['parents'] else 'nothing'}</li>",
            f"<li>Children: {names(children)}</li>",
            f"<li>Died on {site.daylink(site.day(b.get('died', b['born'])), up)}</li>" if not b["alive"] else "<li>Alive</li>",
            f"<li>Thinks with: {esc(b.get('mind', 'unknown'))}</li>"]  # fmt: skip
    if site.base:
        life.append(f'<li>Its repository: <a href="{esc(site.base)}/{name}">{name}</a></li>')
    memory = "\n".join(w.read(name, "MEMORY.md").splitlines()[-12:])
    body = ["<ul>", *life, "</ul>",
            f"<h2>Its nature ({esc(b['nature_file'])})</h2>", f"<pre>{esc(w.read(name, b['nature_file']).strip()) or '(empty)'}</pre>",
            "<h2>The last lines of its memory</h2>", f"<pre>{esc(memory.strip()) or '(empty)'}</pre>",
            "<h2>Relations</h2>", "<ul>", f"<li>It turned to: {ranked(said)}</li>", f"<li>Turned to it: {ranked(heard)}</li>", "</ul>",
            "<h2>Its events</h2>", "<ol>" + "".join(site.event(e, up) for e in events) + "</ol>" if events else "<p>None yet.</p>"]  # fmt: skip
    return site.page(name, body, up)


def threads(site: Site) -> str:
    mentions: dict[str, list[dict]] = {}
    for e in site.w.chronicle:
        for handle in sorted({f"{m[1]}#{m[2]}" for m in REF.finditer(e["line"])}):
            mentions.setdefault(handle, []).append(e)
    body = ["<p>Every exchange between beings as one piece: what was opened, what was said, felt and decided.</p>"]
    for t in site.threads:
        handle = f"{t['repo']}#{t['number']}"
        anchor = f' id="{site.anchors[handle]}"' if handle in site.anchors else ""
        part = [f"<section{anchor}><h2>{esc(handle)}: {esc(t['title'])}</h2>",
                f'<p class="dim">{esc(KIND.get(t["kind"], t["kind"]))} by {site.who(t["author"])} at {site.who(t["repo"])}, '
                f"opened on {site.daylink(site.day(t.get('opened', 0)))}{site.outside(t)}</p>"]  # fmt: skip
        if t["kind"] == "pull":
            part.append(f"<p>Wants to {'replace all of' if t.get('mode') == 'replace' else 'add to'} {esc(t.get('path', ''))}:</p>")
        part.append(f"<blockquote>{esc(t['body'])}</blockquote>")
        part += [f"<p>{site.who(c['author'])} said:</p><blockquote>{esc(c['body'])}</blockquote>" for c in t["comments"]]
        if t["reactions"]:
            part.append("<p>Feelings: " + ", ".join(f"{site.who(r['author'])} {esc(r['emoji'])}" for r in t["reactions"]) + "</p>")
        part += [f"<p>Decision of {site.who(r['author'])}: {esc(r['verdict'])}, &quot;{esc(r['body'])}&quot;</p>" for r in t["reviews"]]
        part.append(f"<p>Final state: <strong>{esc(t['state'])}</strong></p>")
        if mentions.get(handle):
            part.append("<p>In the chronicle:</p><ol>" + "".join(site.event(e) for e in mentions[handle]) + "</ol>")
        body.append("".join(part) + "</section>")
    if not site.threads:
        body.append("<p>No exchange yet.</p>")
    return site.page("Threads", body)


def feed(site: Site) -> str:
    w = site.w
    items = []  # (round, id, title, link)
    for name, b in w.beings.items():
        page = f"being/{name}.html" if name in site.pages else "family.html"
        items.append((b["born"], f"birth:{name}", f"{name} was born", page))
        if not b["alive"] and "died" in b:
            items.append((b["died"], f"death:{name}", f"{name} died", page))
    for e in w.chronicle:
        age = AGE.fullmatch(e["line"]) if e["actor"] is None else None
        if age:
            items.append((e["round"], f"age:{age[1]}", f"The age {age[1]} begins", f"timeline.html#day-{site.day(e['round'])}"))
    for i in w.interventions:
        reason = f", reason: {i['reason']}" if i.get("reason") else ""
        items.append(
            (i.get("round", 0), f"intervention:{i.get('n')}", f"Intervention in {i.get('repo')}: {i.get('kind')}{reason}", "index.html#interventions")
        )
    for n, a in enumerate(w.s["alarms"], 1):
        items.append((a.get("round", 0), f"alarm:{n}", f"Alarm of the warden: {a.get('what')}", "index.html#alarms"))
    entries = [f'<entry><id>urn:eve:{esc(key)}</id><title type="text">{esc(title)}</title><updated>{site.stamp(round_)}</updated>'
               f'<link rel="alternate" href="{esc(link)}"/><content type="text">{esc(title)}</content></entry>'
               for round_, key, title, link in sorted(items, key=lambda x: (-int(x[0]), x[1]))]  # fmt: skip
    return "\n".join([
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        '<id>urn:eve:chronicle</id><title type="text">The chronicle of a universe: major events</title>',
        f'<updated>{site.stamp(w.s["round"])}</updated><author><name>the tick</name></author><link rel="self" href="feed.xml"/>',
        *entries, "</feed>", ""])  # fmt: skip


def build(world, out: Path, base_url: str | None = None) -> list[str]:
    """Write the site into `out` and return the relative paths written, sorted. Reads the world, never changes it."""
    site = Site(world, base_url)
    files = {"style.css": CSS, "index.html": index(site), "timeline.html": timeline(site), "family.html": family(site),
             "threads.html": threads(site), "feed.xml": feed(site)}  # fmt: skip
    files |= {f"being/{name}.html": being(site, name) for name in site.pages}
    for rel, text in files.items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(text.encode("utf-8"))
    return sorted(files)
