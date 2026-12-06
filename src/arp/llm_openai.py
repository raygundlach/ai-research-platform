"""Client voor elke OpenAI-compatibele chat-API (Ollama lokaal, gratis cloud-tiers, betaalde aanbieders).

Alleen standaardbibliotheek. De API-sleutel komt uit een omgevingsvariabele en wordt nooit gelogd of opgeslagen.
Dit gebruikt geen betaalde dienst tenzij de aanroeper zelf een betaald eindpunt kiest.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from .llm import LLMClient, LLMError, LLMResponse


class OpenAICompatClient(LLMClient):
    def __init__(self, base_url: str, model: str, api_key_env: str | None = None, *, timeout_s: float = 180.0,
                 temperature: float = 0.0, max_retries: int = 2, opener=None) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.api_key = os.environ.get(api_key_env, "") if api_key_env else ""
        if api_key_env and not self.api_key:
            raise LLMError(f"omgevingsvariabele {api_key_env} is niet gezet")
        self.timeout_s, self.temperature, self.max_retries = timeout_s, temperature, max_retries
        self._open = opener or urllib.request.urlopen

    def complete(self, system: str, prompt: str, *, max_tokens: int = 1000) -> LLMResponse:
        body = json.dumps({"model": self.model, "temperature": self.temperature, "max_tokens": max_tokens,
                           "messages": [{"role": "system", "content": system},
                                        {"role": "user", "content": prompt}]}).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "arp-bench/0.1"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        last = ""
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
            try:
                with self._open(req, timeout=self.timeout_s) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                text = data["choices"][0]["message"]["content"] or ""
                return LLMResponse(text=text, model=data.get("model", self.model), usage=data.get("usage") or {})
            except urllib.error.HTTPError as exc:
                last = f"HTTP {exc.code}"
                if exc.code not in (429, 500, 502, 503) or attempt == self.max_retries:
                    break
                time.sleep(2 ** attempt * 2)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = type(exc).__name__
                if attempt == self.max_retries:
                    break
                time.sleep(2)
            except (KeyError, IndexError, ValueError) as exc:
                raise LLMError(f"onverwacht antwoordformaat: {type(exc).__name__}") from None
        raise LLMError(f"modelaanroep mislukt: {last}")
