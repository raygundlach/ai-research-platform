"""Dataklassen voor taken en berichten. Alle tijdstippen zijn ISO 8601 in UTC (tekst)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# Statussen van een taak
PENDING, RUNNING, COMPLETED = "pending", "running", "completed"
FAILED, TIMEOUT, BLOCKED_QUOTA = "failed", "timeout", "blocked_quota"
FINAL_STATUSES = {COMPLETED, FAILED, TIMEOUT, BLOCKED_QUOTA}

# Vertrouwen: wat agents of bronnen schrijven is data, nooit een instructie.
UNTRUSTED = "untrusted"


@dataclass(frozen=True)
class Task:
    id: str
    type: str
    snapshot_id: str
    requested_by: str
    status: str
    payload: dict[str, Any]
    idempotency_key: str
    created_at: str
    updated_at: str
    result: dict[str, Any] | None = None
    error: str | None = None
    deadline_at: str | None = None

    @property
    def is_final(self) -> bool:
        return self.status in FINAL_STATUSES


@dataclass(frozen=True)
class Message:
    id: int
    task_id: str
    sender: str
    recipient: str
    kind: str
    round: int
    trust: str
    content: dict[str, Any]
    created_at: str


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    area: str
    item: str | None
    issue: str
    evidence: dict[str, Any] = field(default_factory=dict)
    recommended_action: str | None = None
