"""A small local language model behind an OpenAI-compatible chat endpoint: llama.cpp's server, Ollama (/v1), LM Studio,
vLLM. Nothing is sent anywhere else. A 3-4B model at 4-bit (Qwen 3 4B, Gemma 3 4B, Phi-4-mini) runs on CPU in ~3 GB.

The model only ever proposes; callers check every answer against hard facts before showing it."""
from __future__ import annotations

import json
import os

import requests

TIMEOUT = (10, 300)  # CPU inference is slow; a review is a background job


class LLMError(RuntimeError):
    pass


class LocalLLM:
    def __init__(self, url: str, model: str, key: str | None = None, *, http=None, timeout=TIMEOUT):
        self.url, self.model, self._key = url.rstrip("/"), model, key
        self.http, self.timeout = http or requests.Session(), timeout

    def json(self, system: str, user: str) -> dict:
        """One chat completion that must come back as a JSON object (temperature 0, JSON mode)."""
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        body = {"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        try:
            resp = self.http.post(f"{self.url}/chat/completions", json=body, headers=headers, timeout=self.timeout,
                                  allow_redirects=False)
        except requests.RequestException as exc:
            raise LLMError(f"model endpoint unreachable ({type(exc).__name__})") from None
        if resp.status_code != 200:
            raise LLMError(f"model endpoint answered HTTP {resp.status_code}")
        try:
            text = resp.json()["choices"][0]["message"]["content"]
            text = text[text.find("{"):text.rfind("}") + 1]  # some models wrap JSON in prose or <think> blocks
            out = json.loads(text)
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMError("model answer was not a JSON object") from None
        if not isinstance(out, dict):
            raise LLMError("model answer was not a JSON object")
        return out


def from_env(env=os.environ) -> tuple[LocalLLM | None, str | None]:
    """(client, error). CADENCE_LLM_URL (e.g. http://unraid:11434/v1) and CADENCE_LLM_MODEL (e.g. qwen3:4b) turn it
    on; CADENCE_LLM_KEY is optional. Unset means off."""
    url, model = env.get("CADENCE_LLM_URL"), env.get("CADENCE_LLM_MODEL")
    if not url and not model:
        return None, "no model configured: set CADENCE_LLM_URL and CADENCE_LLM_MODEL"
    if not (url and model):
        return None, "set both CADENCE_LLM_URL and CADENCE_LLM_MODEL"
    return LocalLLM(url, model, env.get("CADENCE_LLM_KEY") or None), None
