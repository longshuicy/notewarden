"""Minimal client for a LOCAL Ollama server. Refuses any other host."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import urlparse

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_URL = "http://127.0.0.1:11434"


class OllamaError(Exception):
    pass


class OllamaBadAnswer(OllamaError):
    """The model replied, but not with usable JSON. Skip that note; don't stop the whole run."""


# Ollama's default context window (often 4k-8k tokens) silently cuts off longer prompts, such as the
# folder-plan prompt with hundreds of note samples. Size it to each prompt instead.
MIN_CTX, MAX_CTX, CTX_STEP = 16384, 131072, 8192  # one size for all short prompts: no reloads
ANSWER_ROOM = 8192  # the answer, plus reasoning for models that think first (gpt-oss)


def context_for(prompt: str) -> int:
    """A context window that fits `prompt` (about 3 characters a token, erring high) and its answer."""
    need = len(prompt) // 3 + ANSWER_ROOM
    return min(MAX_CTX, max(MIN_CTX, -(-need // CTX_STEP) * CTX_STEP))


class Ollama:
    def __init__(self, model: str, url: str = DEFAULT_URL, keep_alive: str = "5m", timeout: int = 600):
        host = urlparse(url).hostname
        if host not in ALLOWED_HOSTS:
            raise OllamaError(f"Refusing to use a non-local Ollama host: {host!r}")
        self.model, self.url, self.keep_alive, self.timeout = model, url.rstrip("/"), keep_alive, timeout
        # Never pick up a system HTTP proxy: requests must go straight to localhost.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            self.url + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.URLError as e:
            raise OllamaError("Ollama is not running. Start it with `ollama serve` or open the Ollama app.") from e

    def _get(self, path: str) -> dict:
        try:
            with self._opener.open(self.url + path, timeout=10) as r:
                return json.loads(r.read())
        except urllib.error.URLError as e:
            raise OllamaError("Ollama is not running.") from e

    def version(self) -> str:
        return self._get("/api/version").get("version", "?")

    def models(self) -> list[str]:
        return [m["name"] for m in self._get("/api/tags").get("models", [])]

    def json(self, prompt: str, schema: dict | None = None, images: list[str] | None = None) -> dict:
        """Ask for a JSON answer. `schema` (JSON Schema) uses Ollama structured outputs."""
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "format": schema or "json",
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "num_ctx": context_for(prompt)},
        }
        if images:
            payload["images"] = images
        for _ in range(2):
            raw = self._post("/api/generate", payload).get("response", "")
            try:
                res = json.loads(raw)
                if isinstance(res, dict):
                    return res
            except json.JSONDecodeError:
                pass
            payload["options"]["temperature"] = 0.3  # same input at temperature 0 gives the same bad answer
        raise OllamaBadAnswer("The model's answer was not valid JSON.")
