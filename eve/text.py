"""Text hygiene: everything a being writes passes through here before it is stored or shown."""

import re
import unicodedata

PATH_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*){0,2}\.md$", re.IGNORECASE)
NAME_RE = re.compile(r"^[a-z][a-z0-9]{2,19}$")
HANDLE_RE = re.compile(r"^([a-z][a-z0-9-]{2,19})#(\d{1,6})$")


def clean(text: object, limit: int) -> str:
    """Neutralise what could reach outside the world: links, mentions, references, markup."""
    text = unicodedata.normalize("NFC", str(text))
    text = "".join(ch for ch in text if ch == "\n" or ch.isprintable())
    text = re.sub(r"<[^>\n]{0,200}>", "", text)  # HTML
    text = re.sub(r"\]\([^)\n]*\)", "]", text)  # Markdown link and image targets
    text = re.sub(r"(?m)^\s*\[[^\]\n]+\]:\s*\S.*$", "", text)  # Markdown reference definitions
    text = re.sub(r"(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)\S+", "[somewhere outside]", text)  # links
    text = re.sub(r"(?<![:\w/])//\w\S*", "[somewhere outside]", text)  # protocol-relative links
    text = re.sub(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+", "[someone outside]", text)  # addresses
    text = re.sub(r"(?<!\w)@(?=\w)", "", text)  # mentions would notify real accounts
    text = re.sub(r"(\w)/([\w.-]+)#(?=\d)", r"\1 / \2 no. ", text)  # cross-repository references
    text = re.sub(r"(?<!\w)#(?=\d)", "no. ", text)  # issue references
    text = re.sub(r"(?i)\bGH-(?=\d)", "no. ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:limit].rstrip()


# What the world has no words for. Deterministic, so it only catches what can be listed: ways to reach outside,
# and the names of the machinery the world runs on. It cannot know the name of a real person.
OUTSIDE = [
    (r"(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)\S+|\b[\w-]+\.(?:com|org|net|io|dev|ai|app|co|me|info|xyz)\b", "a way out of the world"),
    (r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+|(?<!\w)@\w{2,}|(?:\+?\d[\s().-]?){8,}", "a way to reach someone outside"),
    (r"(?i)\b(?:github|gitlab|git|repositor(?:y|ies)|commits?|pull requests?|workflows?|openai|chatgpt|gpt|anthropic|claude|gemini|"
     r"copilot|llama|qwen|mistral|ministral|gemma|granite|hugging ?face|microsoft|google|alibaba|ibm|nvidia|facebook|instagram|"
     r"tiktok|twitter|youtube|reddit|discord|telegram|whatsapp|wikipedia|linux|windows|python|json|api|llm|"
     r"language models?|ai models?|as an ai|artificial intelligence|prompts?|tokens?|users?)\b", "a thing that does not exist in the world"),
]  # fmt: skip


def unspeakable(text: object) -> str | None:
    """Why these words cannot be said in the world, or None."""
    text = unicodedata.normalize("NFKC", str(text))
    return next((why for pattern, why in OUTSIDE if re.search(pattern, text)), None)


def excerpt(text: str, limit: int) -> str:
    """One line of someone's words, for showing inside a prompt."""
    flat = " ".join(clean(text, 10 * limit).split()).replace('"', "'")
    return flat if len(flat) <= limit else flat[: limit - 3].rstrip() + "..."


def safe_path(path: str) -> str | None:
    """Beings may only write Markdown files inside their own repository."""
    path = path.strip().lower()
    if path and "." not in path.rsplit("/", 1)[-1]:
        path += ".md"
    return path if PATH_RE.match(path) and len(path) <= 60 else None


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts if len(p.strip()) > 3 and not p.strip().startswith("#")]


def mix(a: str, b: str, rng, limit: int) -> str:
    """Recombine two natures sentence by sentence, the way two parents make a child."""
    sa, sb = sentences(a), sentences(b)
    out = []
    for i in range(max(len(sa), len(sb))):
        pick = sa if rng.random() < 0.5 else sb
        if i < len(pick) and pick[i] not in out:
            out.append(pick[i])
    if not out:
        out = (sa or sb)[:1]
    return clean(" ".join(out), limit)
