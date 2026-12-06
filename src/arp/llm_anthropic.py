"""Koppeling met de Anthropic API (officiële SDK). Standaardmodel: Claude Haiku 5.5, het goedkoopste model.

Kosten: betaald per gebruik (Haiku 5.5: 0,10 $ per miljoen invoertokens en 0,50 $ per miljoen uitvoertokens bij
prompts tot 100K tokens). Begrenzing zit op drie plaatsen: een maximum aantal aanroepen per taak (`BudgetedLLM`),
een dagquotum per agent (orchestrator) en de maandlimiet die de eigenaar zelf in de Anthropic Console instelt.
De sleutel komt alleen uit de omgeving (`ANTHROPIC_API_KEY`) en wordt nooit gelogd.
"""
from __future__ import annotations

import logging
import os
from typing import Mapping

from .llm import LLMClient, LLMError, LLMResponse

log = logging.getLogger("arp.llm")
DEFAULT_MODEL = "claude-haiku-5-5"
# USD per miljoen tokens, prompts tot 100K tokens (bron: prijslijst van Anthropic, gecontroleerd 2026-12-06)
PRICES = {"claude-haiku-5-5": (0.10, 0.50)}


def estimate_cost_usd(model: str, usage: Mapping[str, int]) -> float | None:
    price = PRICES.get(model)
    if not price:
        return None
    return (usage.get("input_tokens", 0) * price[0] + usage.get("output_tokens", 0) * price[1]) / 1_000_000


class AnthropicLLM(LLMClient):
    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "low", min_max_tokens: int = 2048,
                 timeout_s: float = 120.0, client=None) -> None:
        self.model, self.effort, self.min_max_tokens = model, effort, min_max_tokens
        self.total_usage = {"input_tokens": 0, "output_tokens": 0}
        if client is None:
            try:
                import anthropic
            except ImportError as exc:  # pragma: no cover
                raise LLMError("anthropic-SDK ontbreekt: installeer met  pip install 'arp[llm]'") from exc
            if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
                raise LLMError("geen ANTHROPIC_API_KEY ingesteld")
            client = anthropic.Anthropic(timeout=timeout_s, max_retries=2)
        self.client = client

    def complete(self, system: str, prompt: str, *, max_tokens: int = 1000) -> LLMResponse:
        try:
            resp = self.client.messages.create(
                model=self.model,
                # adaptive thinking telt mee in max_tokens: geef ruimte zodat het JSON-antwoord niet afkapt
                max_tokens=max(max_tokens, self.min_max_tokens),
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": self.effort},
            )
        except Exception as exc:  # noqa: BLE001 - details (kunnen verzoekinhoud bevatten) niet doorgeven
            status = getattr(exc, "status_code", None)
            raise LLMError(f"modelaanroep mislukt: {type(exc).__name__}" + (f" (HTTP {status})" if status else "")) \
                from None
        if resp.stop_reason == "refusal":
            raise LLMError("model weigerde het verzoek (refusal)")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        usage = {"input_tokens": int(resp.usage.input_tokens), "output_tokens": int(resp.usage.output_tokens)}
        for k, v in usage.items():
            self.total_usage[k] += v
        cost = estimate_cost_usd(self.model, usage)
        log.info("model %s: %d in, %d uit tokens%s", self.model, usage["input_tokens"], usage["output_tokens"],
                 f" (~${cost:.5f})" if cost is not None else "")
        return LLMResponse(text=text, model=self.model, usage=usage)

    def total_cost_usd(self) -> float | None:
        return estimate_cost_usd(self.model, self.total_usage)


def build_llm(env: Mapping[str, str]) -> LLMClient | None:
    """Maakt het model uit de omgeving, of None als geen model is ingesteld (dan draaien alleen deterministische agents)."""
    provider = env.get("ARP_LLM_PROVIDER", "").lower()
    if not provider:
        return None
    if provider == "anthropic":
        return AnthropicLLM(env.get("ARP_LLM_MODEL", DEFAULT_MODEL), env.get("ARP_LLM_EFFORT", "low"))
    raise LLMError(f"onbekende ARP_LLM_PROVIDER: {provider!r} (verwacht 'anthropic')")


DEFAULT_QUOTA = {"news": 50, "research": 30, "devils_advocate": 30}   # runs per dag; elke run heeft eigen max. aanroepen


def parse_quota(env: Mapping[str, str]) -> dict[str, int]:
    """ARP_DAILY_QUOTA='news=50,research=30,devils_advocate=30' overschrijft de standaardwaarden."""
    quota = dict(DEFAULT_QUOTA)
    for part in filter(None, (p.strip() for p in env.get("ARP_DAILY_QUOTA", "").split(","))):
        name, _, value = part.partition("=")
        if name.strip() in quota and value.strip().isdigit():
            quota[name.strip()] = int(value)
    return quota
