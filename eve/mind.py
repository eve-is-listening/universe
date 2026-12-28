"""The thinking. A mind gets a prompt and a JSON schema and returns one decision.

The engine can hold two minds: the everyday one, and a stronger one for rare clear moments.
"""

import json
import random
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod


def parse(raw: str) -> dict | None:
    """Parse a decision; repair an answer that was cut off inside its last string."""
    for candidate in (raw, raw + '"}', raw + "}"):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


class Mind(ABC):
    name = "mind"

    @abstractmethod
    def decide(self, system: str, prompt: str, schema: dict, seed: int, hints: dict) -> tuple[dict | None, dict]:
        """Return (decision or None, measurements). `hints` is for minds that cannot read."""


class ScriptedMind(Mind):
    """Plays back decisions. For tests: a callable gets (hints, prompt) and returns a decision."""

    name = "scripted"

    def __init__(self, script):
        self.script = script
        self.prompts: list[str] = []

    def decide(self, system, prompt, schema, seed, hints):
        self.prompts.append(prompt)
        if callable(self.script):
            return self.script(hints, prompt), {}
        return (self.script.pop(0) if self.script else {"action": "rest"}), {}


class RandomMind(Mind):
    """Chooses uniformly among what is possible. The baseline: physics without thought."""

    def __init__(self, name: str = "random", rest: float = 0.0):
        self.name, self.rest = name, rest  # rest: how often it simply rests; a frugal temperament

    def decide(self, system, prompt, schema, seed, hints):
        rng = random.Random(seed)
        action = "rest" if rng.random() < self.rest else rng.choice(hints["actions"])
        others = hints["others"] or [""]
        threads = hints["threads"] or [""]
        roomy = hints["roomy"] if action == "propose" else others  # a place with no room is no target for a proposal
        target = rng.choice(hints["decidable"] or threads) if action in ("decide", "speak") else rng.choice(roomy)
        target = rng.choice(hints[{"answer": "said", "feel": "talk"}[action]]) if action in ("answer", "feel") else target
        if action == "amend":
            return {"action": action, "target": rng.choice(hints["laws"]), "mode": rng.choice(["more", "less"]), "text": "it should be so"}, {}
        words = " ".join(rng.choice(["stone", "light", "river", "hunger", "song", "door", "ash", "seed"]) for _ in range(12))
        return {
            "thought": "", "action": action, "target": target, "path": rng.choice(["notes", "NATURE", "songs"]),
            "mode": rng.choice(["add", "replace"]), "verdict": rng.choice(["accept", "refuse", "partial"]),
            "amount": rng.randint(1, 3), "title": rng.choice(["", "a thing"]), "remember": "", "text": words,
        }, {}  # fmt: skip


class ServerMind(Mind):
    """An OpenAI-compatible chat endpoint, such as a local llama-server. No key is ever sent."""

    def __init__(self, url: str, name: str = "server", temperature: float = 0.8, max_tokens: int = 400, extra: dict | None = None):
        self.url, self.name, self.temperature, self.max_tokens = url.rstrip("/"), name, temperature, max_tokens
        self.extra = extra or {}

    def decide(self, system, prompt, schema, seed, hints):
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "decision", "strict": True, "schema": schema}},
            "temperature": self.temperature, "max_tokens": self.max_tokens, "seed": seed,
            "chat_template_kwargs": {"enable_thinking": False}, "cache_prompt": True,
        } | self.extra  # fmt: skip
        request = urllib.request.Request(
            self.url + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        start = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=900) as response:
                answer = json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 400 and hints.get("loose") and schema is not hints["loose"]:  # it cannot take this schema
                decision, meta = self.decide(system, prompt, hints["loose"], seed, hints)
                return decision, meta | {"loose": True}
            return None, {"error": str(error), "seconds": time.monotonic() - start}
        except (OSError, ValueError) as error:
            return None, {"error": str(error), "seconds": time.monotonic() - start}
        raw = answer["choices"][0]["message"].get("content") or ""
        usage, timings = answer.get("usage", {}), answer.get("timings", {})
        meta = {
            "raw": raw, "seconds": round(time.monotonic() - start, 2), "mind": self.name,
            "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
            "cached_tokens": timings.get("cache_n"), "prompt_per_second": timings.get("prompt_per_second"),
            "predicted_per_second": timings.get("predicted_per_second"),
        }  # fmt: skip
        return parse(raw), meta
