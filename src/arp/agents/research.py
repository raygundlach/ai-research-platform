"""Research Agent en Devil's Advocate. Beide werken alleen met meegegeven bewijs en citeren alleen bestaande bewijs-ID's.

Research: payload {"question", "evidence": [{"id", "text", "source"}], optioneel "previous_thesis" en "objections"
(voor een herziening na kritiek)} -> {"thesis", "confidence", "supporting", "caveats"}.
Devil's Advocate: payload {"question", "evidence", "thesis"} -> {"verdict", "objections": [...]}.
De agents beslissen niets: ze sturen hun uitkomst als bericht aan de hoofdredacteur ('claude').
"""
from __future__ import annotations

from ..llm import BudgetedLLM, LLMClient, ask_json, wrap_data
from ..models import Finding
from ..orchestrator import Agent, TaskContext

RESEARCH = "research.thesis"
DEVIL = "devils_advocate.challenge"
VERDICTS = {"houdbaar", "zwak", "weerlegd"}
SEVERITIES = {"hoog", "midden", "laag"}

RESEARCH_SYSTEM = (
    "Je bent de Research Agent van een Nederlandstalig AI-marktrapport. Formuleer een onderbouwde stelling op de "
    'vraag, uitsluitend op basis van het aangeleverde bewijs. Geef JSON met "thesis" (max. 3 zinnen Nederlands), '
    '"confidence" (getal 0 tot 1), "supporting" (lijst bewijs-ID\'s die je werkelijk gebruikt) en "caveats" '
    "(lijst beperkingen). Verzin geen bronnen of cijfers. Als er kritiek is meegegeven, verwerk die of leg uit "
    "waarom niet in een caveat."
)
DEVIL_SYSTEM = (
    "Je bent de Devil's Advocate. Zoek de sterkste tegenargumenten tegen de stelling, uitsluitend op basis van "
    'het aangeleverde bewijs en logische gaten. Geef JSON met "verdict" ("houdbaar", "zwak" of "weerlegd") en '
    '"objections": lijst van {"point" (tekst), "severity" ("hoog", "midden" of "laag"), "evidence_ids" (lijst)}. '
    "Zeg eerlijk 'houdbaar' met een lege lijst als er geen echte bezwaren zijn. Ernst: 'hoog' alleen als het "
    "aangeleverde bewijs de stelling zelf feitelijk tegenspreekt of de stelling een bewering doet zonder enige "
    "grond in het bewijs. Ontbrekende context, kleine steekproeven, prognoses in plaats van realisaties en "
    "alternatieve verklaringen zijn hoogstens 'midden'. Beoordeel alleen wat de stelling zegt, niet wat ze "
    "had kunnen zeggen. Verdict 'weerlegd' alleen bij minstens één 'hoog' bezwaar."
)


def _evidence(payload: dict) -> list[dict]:
    ev = payload.get("evidence", [])
    if not isinstance(ev, list) or not ev:
        raise ValueError("payload.evidence moet een niet-lege lijst zijn")
    return [{"id": str(e["id"]), "text": str(e.get("text", "")), "source": e.get("source")} for e in ev[:30]]


def _evidence_block(evidence: list[dict]) -> str:
    return "\n".join(wrap_data(f"bewijs:{e['id']}", e["text"], 1500) for e in evidence)


def _real_ids(ids, known: set[str]) -> tuple[list[str], list[str]]:
    given = [str(i) for i in ids] if isinstance(ids, list) else []
    return [i for i in given if i in known], [i for i in given if i not in known]


class ResearchAgent(Agent):
    name = "research"
    task_types = (RESEARCH,)

    def __init__(self, llm: LLMClient, max_calls_per_task: int = 3) -> None:
        self.llm, self.max_calls = llm, max_calls_per_task

    def handle(self, ctx: TaskContext) -> dict:
        p = ctx.task.payload
        evidence = _evidence(p)
        known = {e["id"] for e in evidence}
        parts = [f"Vraag: {p['question']}", _evidence_block(evidence)]
        if p.get("previous_thesis"):
            parts.append(wrap_data("vorige-stelling", p["previous_thesis"], 1500))
        if p.get("objections"):
            parts.append(wrap_data("kritiek", "\n".join(f"- {o.get('point', '')}" for o in p["objections"]), 3000))
        raw = ask_json(BudgetedLLM(self.llm, self.max_calls), RESEARCH_SYSTEM, "\n\n".join(parts), max_tokens=800)
        thesis = raw.get("thesis")
        if not isinstance(thesis, str) or not thesis.strip():
            raise ValueError("modelantwoord bevat geen stelling")
        supporting, invented = _real_ids(raw.get("supporting"), known)
        try:
            confidence = min(1.0, max(0.0, float(raw.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        caveats = [c[:300] for c in raw.get("caveats", []) if isinstance(c, str)] if isinstance(
            raw.get("caveats"), list) else []
        findings = []
        if invented:
            findings.append(Finding("RESEARCH-UNKNOWN-CITATION", "warning", "research", None,
                                    "Stelling verwijst naar bewijs-ID's die niet zijn aangeleverd; genegeerd.",
                                    {"ids": invented}))
        if not supporting:
            findings.append(Finding("RESEARCH-NO-SUPPORT", "warning", "research", None,
                                    "Stelling heeft geen bestaand bewijs als onderbouwing.", {}))
            confidence = min(confidence, 0.2)
        ctx.store.save_findings(ctx.task.id, ctx.task.snapshot_id, findings)
        result = {"thesis": thesis.strip()[:900], "confidence": confidence, "supporting": supporting,
                  "caveats": caveats}
        ctx.send("claude", "research_thesis", {"question": p["question"], **result})
        return result


class DevilsAdvocateAgent(Agent):
    name = "devils_advocate"
    task_types = (DEVIL,)

    def __init__(self, llm: LLMClient, max_calls_per_task: int = 3) -> None:
        self.llm, self.max_calls = llm, max_calls_per_task

    def handle(self, ctx: TaskContext) -> dict:
        p = ctx.task.payload
        evidence = _evidence(p)
        known = {e["id"] for e in evidence}
        prompt = "\n\n".join([f"Vraag: {p['question']}", wrap_data("stelling", p["thesis"], 1500),
                              _evidence_block(evidence)])
        raw = ask_json(BudgetedLLM(self.llm, self.max_calls), DEVIL_SYSTEM, prompt, max_tokens=800)
        objections = []
        for o in raw.get("objections", []) if isinstance(raw.get("objections"), list) else []:
            if not isinstance(o, dict) or not isinstance(o.get("point"), str) or not o["point"].strip():
                continue
            ids, _ = _real_ids(o.get("evidence_ids"), known)
            sev = o.get("severity") if o.get("severity") in SEVERITIES else "midden"
            objections.append({"point": o["point"].strip()[:500], "severity": sev, "evidence_ids": ids})
        verdict = raw.get("verdict") if raw.get("verdict") in VERDICTS else "zwak"
        if verdict == "houdbaar" and any(o["severity"] == "hoog" for o in objections):
            verdict = "zwak"               # tegenspraak in het modelantwoord: kies de voorzichtige uitkomst
        result = {"verdict": verdict, "objections": objections}
        ctx.send("claude", "devils_advocate_challenge", {"question": p["question"], **result})
        return result
