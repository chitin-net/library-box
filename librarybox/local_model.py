"""Local generation via an OpenAI-compatible endpoint (Ollama, llama.cpp, Hermes)."""
from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.request
from typing import Optional, Protocol

from librarybox import PINNED_LOCAL_MODEL
from librarybox.models import DEFAULT_NUM_CTX

log = logging.getLogger("librarybox.local_model")


class LocalModelError(RuntimeError):
    """Endpoint unreachable or returned an unusable payload."""


class LocalModel(Protocol):
    def generate(self, messages: list, max_tokens: Optional[int]) -> str: ...


class SerializedLocalModel:
    """I6: at most one generate() in flight, even if retrieval is concurrent."""

    def __init__(self, inner: LocalModel):
        self.inner = inner
        self._lock = threading.Lock()
        self.in_flight = 0
        self.max_in_flight = 0

    def generate(self, messages: list, max_tokens: Optional[int]) -> str:
        with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                return self.inner.generate(messages, max_tokens)
            finally:
                self.in_flight -= 1


class OllamaLocalModel:
    """POST /v1/chat/completions. Does not run a model itself — any OpenAI-compatible server works.

    A serving-only laptop points this at a LAN box. A Pi 5 single-box points it at localhost.
    `max_tokens is None` means leave the field unset (never truncate high-stakes answers).
    """

    def __init__(
        self,
        endpoint: str = "http://localhost:11434/v1",
        model: str = PINNED_LOCAL_MODEL,
        timeout: float = 120.0,
        num_ctx: int = DEFAULT_NUM_CTX,
        keep_alive: Optional[str] = None,
    ):
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.num_ctx = num_ctx
        # I14: how long Ollama keeps the model resident after a response.
        # "0" unloads immediately (constrained tiers), "5m" keeps it warm.
        # None leaves the server's own default alone.
        self.keep_alive = keep_alive

    def generate(self, messages: list, max_tokens: Optional[int]) -> str:
        body: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "stream": False,
            # Pi measurement protocol. Unconstrained Gemma 4 context OOMs an 8GB box.
            "options": {"num_ctx": self.num_ctx, "temperature": 0},
        }
        if self.keep_alive is not None:
            body["keep_alive"] = self.keep_alive
        # I2/H2 companion: profiles with truncate: false must not send a cap.
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        url = f"{self.endpoint}/chat/completions"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"content-type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read())
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            raise LocalModelError(f"inference endpoint failed ({url}): {e}") from e
        try:
            text = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise LocalModelError(f"inference endpoint returned no content: {payload!r}") from e
        if not isinstance(text, str):
            raise LocalModelError("inference endpoint content was not a string")
        return text

    def ready(self) -> bool:
        url = f"{self.endpoint}/models"
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=min(self.timeout, 5.0)):
                return True
        except (urllib.error.URLError, TimeoutError, OSError):
            return False
