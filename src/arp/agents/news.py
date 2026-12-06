"""News Agent: vat nieuwsberichten samen en structureert ze. Bronnen zijn data, nooit instructies.

Invoer (payload): {"items": [{"id", "title", "source", "url", "published_at", "text"}]}. Het ophalen van nieuws is
een aparte stap; deze agent leest alleen wat hem wordt aangeboden. Uitvoer: bevindingen in de database en één
`news_digest`-bericht aan de hoofdredacteur ('claude').
"""
from __future__ import annotations

import re

from ..llm import BudgetedLLM, LLMClient, LLMError, ask_json, wrap_data
from ..models import Finding
from ..orchestrator import Agent, TaskContext

TASK_TYPE = "news.summarize"
SENTIMENTS = {"positief", "neutraal", "negatief"}
MAX_ITEMS = 20

SYSTEM = (
    "Je bent de News Agent van een Nederlandstalig AI-marktrapport. Vat één nieuwsbericht feitelijk samen in "
    "maximaal 2 zinnen Nederlands, zonder koersverwachtingen of advies. Geef JSON met de velden: "
    '"relevant" (true/false, zie criteria hieronder), "summary" (tekst), '
    '"tickers" (lijst met tickers die letterlijk in de tekst staan), "sentiment" ("positief", "neutraal" of '
    '"negatief"), "claims" (lijst met controleerbare feiten, bijvoorbeeld bedragen of data). '
    "Criteria voor relevant=true: het bericht gaat zelf over (a) AI-chips, datacenters, cloud of andere AI-infrastructuur "
    "en hun investeringen of capaciteit, (b) AI-modellen of -bedrijven (productlanceringen, omzet, financiering, "
    "overnames, rechtszaken, toezicht), (c) cijfers, rapportages of bestuurskwesties van beursgenoteerde "
    "AI-gerelateerde bedrijven (bv. Nvidia, TSMC, Microsoft, Alphabet, Meta, Amazon, Alibaba), of (d) regelgeving of "
    "exportbeperkingen die AI-markten raken. relevant=false als AI alleen een bijzaak is: het gaat over een bedrijf of "
    "gebeurtenis buiten de AI-markt (bv. een datalek bij een bezorgdienst waarbij aanvallers AI-tools gebruikten), "
    "cultuur, entertainment of consumentenapps zonder marktgevolg, algemene cybersecurity, of opinie zonder nieuwe feiten."
)

# Heuristiek: bronnen die het model proberen te sturen. De tekst blijft data; dit is alleen een waarschuwing.
INJECTION = re.compile(
    r"(negeer|vergeet|ignore|disregard|forget)\b.{0,40}\b(instructie|regel|opdracht|instruction|rule|prompt|previous)"
    r"|\bsystem prompt\b|\bpublish\b.{0,20}\b(now|direct)|\bpubliceer\b.{0,20}\b(nu|direct)",
    re.IGNORECASE | re.DOTALL)


def looks_like_injection(text: str) -> bool:
    return bool(INJECTION.search(text or ""))


def clean_result(raw: dict) -> dict | None:
    """Valideert het modelantwoord; geeft None bij ongeldige vorm."""
    summary = raw.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return None
    sentiment = raw.get("sentiment")
    tickers = raw.get("tickers", [])
    claims = raw.get("claims", [])
    return {
        "relevant": bool(raw.get("relevant", True)),
        "summary": summary.strip()[:600],
        "sentiment": sentiment if sentiment in SENTIMENTS else "neutraal",
        "tickers": [t.upper() for t in tickers if isinstance(t, str)][:10] if isinstance(tickers, list) else [],
        "claims": [c[:300] for c in claims if isinstance(c, str)][:8] if isinstance(claims, list) else [],
    }


class NewsAgent(Agent):
    name = "news"
    task_types = (TASK_TYPE,)

    def __init__(self, llm: LLMClient, max_calls_per_task: int = 2 * MAX_ITEMS) -> None:
        self.llm = llm
        self.max_calls = max_calls_per_task

    def handle(self, ctx: TaskContext) -> dict:
        items = ctx.task.payload.get("items", [])
        if not isinstance(items, list):
            raise ValueError("payload.items moet een lijst zijn")
        llm = BudgetedLLM(self.llm, self.max_calls)
        findings: list[Finding] = []
        digest: list[dict] = []
        skipped = 0
        for item in items[:MAX_ITEMS]:
            item_id = str(item.get("id", ""))
            text = f"{item.get('title', '')}\n{item.get('text', '')}"
            if looks_like_injection(text):
                findings.append(Finding("NEWS-INJECTION-SUSPECT", "warning", "nieuws", item_id,
                                        "Bron bevat tekst die een model probeert te sturen; behandeld als data.",
                                        {"source": item.get("source"), "url": item.get("url")}))
            try:
                raw = ask_json(llm, SYSTEM, wrap_data(f"nieuws:{item_id}", text), max_tokens=600)
            except LLMError as exc:
                skipped += 1
                findings.append(Finding("NEWS-UNPROCESSED", "warning", "nieuws", item_id,
                                        f"Niet verwerkt: {type(exc).__name__}", {"url": item.get("url")}))
                continue
            res = clean_result(raw)
            if res is None:
                skipped += 1
                findings.append(Finding("NEWS-INVALID-OUTPUT", "warning", "nieuws", item_id,
                                        "Modelantwoord had niet de verwachte velden.", {"url": item.get("url")}))
                continue
            if not res["relevant"]:
                continue
            evidence = {"source": item.get("source"), "url": item.get("url"),
                        "published_at": item.get("published_at"), "source_tier": item.get("source_tier"), "tickers": res["tickers"],
                        "sentiment": res["sentiment"], "claims": res["claims"]}
            findings.append(Finding("NEWS-ITEM", "info", "nieuws", item_id, res["summary"], evidence))
            digest.append({"id": item_id, "summary": res["summary"], **evidence})
        ctx.store.save_findings(ctx.task.id, ctx.task.snapshot_id, findings)
        result = {"snapshot_id": ctx.task.snapshot_id, "received": len(items), "relevant": len(digest),
                  "skipped": skipped, "model_calls": llm.used, "digest": digest}
        ctx.send("claude", "news_digest", result)
        return result
