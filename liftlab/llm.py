"""The one place LiftLab talks to an LLM.

Everything else calls `get_client()` and uses `complete` / `complete_json`, so
swapping Ollama for a paid API means adding one class here.
"""

import json
from typing import Any, Protocol

import httpx

from liftlab import config


class LLMClient(Protocol):
    model: str

    def complete(self, prompt: str, *, system: str | None = None, schema: dict | None = None) -> str:
        """Return the model's text reply. If `schema` is given, the reply must be JSON matching it."""
        ...


def complete_json(client: LLMClient, prompt: str, schema: dict, *, system: str | None = None) -> Any:
    return json.loads(client.complete(prompt, system=system, schema=schema))


class OllamaClient:
    def __init__(self, model: str = config.LLM_MODEL, base_url: str = config.OLLAMA_URL):
        self.model = model
        self._http = httpx.Client(base_url=base_url, timeout=300)

    def complete(self, prompt: str, *, system: str | None = None, schema: dict | None = None) -> str:
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": prompt})
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0},
        }
        if schema:
            body["format"] = schema
        resp = self._http.post("/api/chat", json=body)
        resp.raise_for_status()
        return resp.json()["message"]["content"]


def get_client() -> LLMClient:
    if config.LLM_PROVIDER == "ollama":
        return OllamaClient()
    raise ValueError(f"Unknown LIFTLAB_LLM_PROVIDER: {config.LLM_PROVIDER!r}")
