"""Data Quality Agent: alleen deterministische controles, bronbewijs, ernst en expliciete blockers.

Leest een snapshot uit een (alleen-lezen) checkout van ai-marktdata. Corrigeert nooit stilzwijgend:
de agent schrijft bevindingen naar de database en meldt ze aan de hoofdredacteur ('claude').
"""
from __future__ import annotations

import hashlib
import json
from importlib import resources
from pathlib import Path

from ..orchestrator import Agent, TaskContext
from . import data_quality_rules as rules

TASK_TYPE = "data_quality.check"
SNAPSHOT_ID_LEN = 16


class SnapshotMismatch(RuntimeError):
    """De bestanden op schijf horen niet bij de snapshot waarvoor de taak is aangemaakt."""


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def snapshot_id_for(report_input_path: str | Path) -> str:
    """Zelfde snapshot-ID als de validator in ai-marktdata: eerste 16 tekens van de sha256 van report_input.json."""
    return file_sha256(report_input_path)[:SNAPSHOT_ID_LEN]


def load_config() -> dict:
    return json.loads((resources.files("arp") / "config" / "data_quality.json").read_text(encoding="utf-8"))


class DataQualityAgent(Agent):
    name = "data_quality"
    task_types = (TASK_TYPE,)

    def __init__(self, data_root: str | Path | None = None, config: dict | None = None) -> None:
        self.data_root = Path(data_root).resolve() if data_root else None
        self.config = config or load_config()

    def _safe(self, value: str) -> Path:
        p = Path(value).resolve()
        if self.data_root is not None and self.data_root not in p.parents and p != self.data_root:
            raise PermissionError(f"pad valt buiten de toegestane datamap: {value}")
        return p

    def handle(self, ctx: TaskContext) -> dict:
        payload = ctx.task.payload
        inp_path, credit_path = self._safe(payload["input_path"]), self._safe(payload["credit_path"])
        sha = file_sha256(inp_path)
        if sha[:SNAPSHOT_ID_LEN] != ctx.task.snapshot_id:
            raise SnapshotMismatch(f"report_input.json heeft id {sha[:SNAPSHOT_ID_LEN]}, "
                                   f"taak verwacht {ctx.task.snapshot_id}")
        report_input = json.loads(inp_path.read_text(encoding="utf-8"))
        credit = json.loads(credit_path.read_text(encoding="utf-8"))
        findings, summary = rules.evaluate(report_input, credit, self.config)
        ctx.store.save_findings(ctx.task.id, ctx.task.snapshot_id, findings)
        text = rules.slack_text(ctx.task.snapshot_id, ctx.task.id[:12], summary, findings)
        ctx.send("claude", "data_quality_report",
                 {"snapshot_id": ctx.task.snapshot_id, "summary": summary, "text": text})
        return {"snapshot_id": ctx.task.snapshot_id, "summary": summary, "findings": len(findings), "text": text}
