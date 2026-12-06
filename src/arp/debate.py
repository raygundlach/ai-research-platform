"""Debat tussen Research Agent en Devil's Advocate, begrensd in rondes en gestuurd via de orchestrator.

Elke stap is een gewone taak (met time-out, quota en idempotentie). Het debat stopt zodra er geen hoge of
middelhoge bezwaren meer zijn, of na `orchestrator.max_rounds` rondes. De uitkomst gaat als bericht naar de
hoofdredacteur ('claude'); er wordt niets gepubliceerd of aangepast.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .agents.research import DEVIL, RESEARCH
from .orchestrator import Orchestrator

OPEN = {"hoog", "midden"}


@dataclass
class DebateResult:
    status: str                       # "afgerond" | "niet-opgelost" | "mislukt"
    thesis: str | None = None
    confidence: float | None = None
    open_objections: list[dict] = field(default_factory=list)
    rounds: int = 0
    task_ids: list[str] = field(default_factory=list)
    error: str | None = None


def run_debate(orch: Orchestrator, snapshot_id: str, question: str, evidence: list[dict]) -> DebateResult:
    """Voert het debat uit en meldt de uitkomst als bericht aan 'claude' (bij de laatste taak van het debat)."""
    out = _run_debate(orch, snapshot_id, question, evidence)
    already = out.task_ids and any(m.kind == "debate_result" for m in
                                   orch.store.list_messages(out.task_ids[-1], recipient="claude"))
    if out.task_ids and not already:      # hetzelfde debat opnieuw uitvoeren geeft geen tweede resultaatbericht
        orch.store.add_message(out.task_ids[-1], "orchestrator", "claude", "debate_result", {
            "question": question, "status": out.status, "thesis": out.thesis, "confidence": out.confidence,
            "open_objections": out.open_objections, "rounds": out.rounds, "task_ids": out.task_ids,
            "error": out.error}, round=0)
    return out


def _run_debate(orch: Orchestrator, snapshot_id: str, question: str, evidence: list[dict]) -> DebateResult:
    out = DebateResult(status="mislukt")
    task, _ = orch.submit(RESEARCH, snapshot_id, {"question": question, "evidence": evidence, "round": 0})
    done = orch.run(task.id)
    out.task_ids.append(task.id)
    if done.status != "completed":
        out.error = f"research {done.status}: {done.error}"
        return out
    thesis = done.result
    for rnd in range(1, orch.max_rounds + 1):
        out.rounds = rnd
        ctask, _ = orch.submit(DEVIL, snapshot_id, {"question": question, "evidence": evidence,
                                                    "thesis": thesis["thesis"], "round": rnd})
        challenge = orch.run(ctask.id)
        out.task_ids.append(ctask.id)
        if challenge.status != "completed":
            out.error = f"devils_advocate {challenge.status}: {challenge.error}"
            break
        objections = [o for o in challenge.result["objections"] if o["severity"] in OPEN]
        out.thesis, out.confidence, out.open_objections = thesis["thesis"], thesis["confidence"], objections
        if not objections:
            out.status = "afgerond"
            return out
        if rnd == orch.max_rounds:
            break
        rtask, _ = orch.submit(RESEARCH, snapshot_id, {
            "question": question, "evidence": evidence, "previous_thesis": thesis["thesis"],
            "objections": objections, "round": rnd})
        revised = orch.run(rtask.id)
        out.task_ids.append(rtask.id)
        if revised.status != "completed":
            out.error = f"research {revised.status}: {revised.error}"
            break
        thesis = revised.result
    out.status = "niet-opgelost" if out.thesis and not out.error else "mislukt"
    return out
