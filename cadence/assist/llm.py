"""Talks to a small local language model through an OpenAI-compatible chat endpoint: llama.cpp's server, Ollama (/v1),
LM Studio or vLLM.

Nothing gets sent anywhere else. A 4B model at 4-bit runs on CPU in about 4-5 GB (Qwen3.5 4B is the default pick, and
there's also Gemma 4 E4B and Phi-4-mini).

Thinking is turned off (reasoning_effort "none"). Every question is just a short pick from a list, and on a CPU a
thinking model spends minutes reasoning before it answers. If you want it to think anyway, set CADENCE_LLM_THINK=1.

The model only ever proposes. Whoever asks it checks every answer against hard facts before showing it to you.
"""
from __future__ import annotations

import json
import os

import requests

TIMEOUT = (10, 300)  # CPU inference is slow; a review is a background job


class LLMError(RuntimeError):
    pass


class LocalLLM:
    def __init__(self, url: str, model: str, key: str | None = None, *, http=None, timeout=TIMEOUT,
                 think: bool = False):
        self.url, self.model, self._key = url.rstrip("/"), model, key
        self.http, self.timeout = http or requests.Session(), timeout
        self._no_think = not think  # dropped for good if the endpoint refuses the field

    def _post(self, body: dict, headers: dict):
        try:
            return self.http.post(f"{self.url}/chat/completions", json=body, headers=headers, timeout=self.timeout,
                                  allow_redirects=False)
        except requests.RequestException as exc:
            raise LLMError(f"model endpoint unreachable ({type(exc).__name__})") from None

    def json(self, system: str, user: str) -> dict:
        """One chat completion that must come back as a JSON object (temperature 0, JSON mode)."""
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        body = {"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self._no_think:
            resp = self._post({**body, "reasoning_effort": "none"}, headers)
            if resp.status_code in (400, 422):  # an endpoint that does not know the field: ask again without it
                self._no_think = False
                resp = self._post(body, headers)
        else:
            resp = self._post(body, headers)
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
    """(client, error). CADENCE_LLM_URL (e.g. http://unraid:11434/v1) and CADENCE_LLM_MODEL (e.g. qwen3.5:4b) turn it
    on; CADENCE_LLM_KEY and CADENCE_LLM_THINK=1 are optional. Unset means off."""
    url, model = env.get("CADENCE_LLM_URL"), env.get("CADENCE_LLM_MODEL")
    if not url and not model:
        return None, "no model configured: set CADENCE_LLM_URL and CADENCE_LLM_MODEL"
    if not (url and model):
        return None, "set both CADENCE_LLM_URL and CADENCE_LLM_MODEL"
    think = (env.get("CADENCE_LLM_THINK") or "").strip().lower() in ("1", "true", "yes", "on")
    return LocalLLM(url, model, env.get("CADENCE_LLM_KEY") or None, think=think), None
