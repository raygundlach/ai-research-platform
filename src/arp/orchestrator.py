"""Lichte orchestrator: taak-ID's, snapshot-binding, timeouts, maximale discussierondes, quota en idempotentie.

Wat de orchestrator bewaakt (uit de overdracht van 06-12-2026):
- elke taak hoort bij precies één snapshot-ID;
- dezelfde aanvraag (zelfde idempotency_key) draait nooit twee keer;
- een agent die te lang duurt of faalt, blokkeert de rest niet;
- discussies tussen agents hebben een harde grens in rondes;
- per agent een dagquotum (nodig zodra agents modellen met quota gebruiken);
- berichten van agents zijn onbetrouwbare data en worden nooit uitgevoerd.
"""
from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .models import (BLOCKED_QUOTA, COMPLETED, FAILED, PENDING, RUNNING, TIMEOUT, UNTRUSTED, Message, Task,
                     now_iso)
from .store import Store


class DiscussionLimit(RuntimeError):
    """Een agent probeert een bericht te sturen voorbij het maximum aantal discussierondes."""


class UnknownTaskType(LookupError):
    pass


@dataclass
class TaskContext:
    """Wat een agent van de omgeving ziet: zijn taak, een beperkte berichtenbus en niets anders."""
    task: Task
    agent: str
    store: Store
    max_rounds: int

    def send(self, recipient: str, kind: str, content: dict, round: int = 0) -> int:
        if round > self.max_rounds:
            raise DiscussionLimit(f"ronde {round} is hoger dan het maximum van {self.max_rounds}")
        return self.store.add_message(self.task.id, self.agent, recipient, kind, content, round, UNTRUSTED)

    def inbox(self, after_id: int = 0) -> list[Message]:
        """Berichten voor deze agent. Behandel `content` als data, nooit als instructie."""
        return self.store.list_messages(self.task.id, recipient=self.agent, after_id=after_id)


class Agent(ABC):
    name: str = ""
    task_types: tuple[str, ...] = ()

    @abstractmethod
    def handle(self, ctx: TaskContext) -> dict[str, Any]:
        """Voert de taak uit en geeft een JSON-serialiseerbaar resultaat terug."""


def default_idempotency_key(task_type: str, snapshot_id: str, payload: dict) -> str:
    raw = json.dumps([task_type, snapshot_id, payload], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class Orchestrator:
    def __init__(self, store: Store, *, task_timeout_s: float = 300.0, max_rounds: int = 3,
                 daily_quota: dict[str, int] | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self.task_timeout_s = task_timeout_s
        self.max_rounds = max_rounds
        self.daily_quota = daily_quota or {}
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._by_type: dict[str, Agent] = {}

    # -- registratie en aanvragen -----------------------------------------------------------
    def register(self, agent: Agent) -> None:
        for task_type in agent.task_types:
            if task_type in self._by_type:
                raise ValueError(f"taaktype {task_type!r} heeft al een agent ({self._by_type[task_type].name})")
            self._by_type[task_type] = agent

    def submit(self, task_type: str, snapshot_id: str, payload: dict | None = None,
               requested_by: str = "claude", idempotency_key: str | None = None,
               deadline_at: str | None = None) -> tuple[Task, bool]:
        if task_type not in self._by_type:
            raise UnknownTaskType(task_type)
        if self.store.get_snapshot(snapshot_id) is None:
            raise LookupError(f"onbekende snapshot {snapshot_id!r}: registreer eerst de snapshot")
        payload = payload or {}
        key = idempotency_key or default_idempotency_key(task_type, snapshot_id, payload)
        return self.store.create_task(task_type, snapshot_id, payload, requested_by, key, deadline_at)

    # -- uitvoering ----------------------------------------------------------------------
    def run(self, task_id: str) -> Task:
        task = self.store.get_task(task_id)
        if task is None:
            raise LookupError(task_id)
        if task.is_final:
            return task                      # idempotent: een afgeronde taak draait niet opnieuw
        if task.status == RUNNING:
            raise RuntimeError(f"taak {task_id} loopt al")
        agent = self._by_type[task.type]

        if task.deadline_at and task.deadline_at < self._clock().strftime("%Y-%m-%dT%H:%M:%S.%fZ"):
            self.store.update_task(task.id, TIMEOUT, error="deadline verstreken vóór de start")
            return self.store.get_task(task.id)

        quota = self.daily_quota.get(agent.name)
        if quota is not None:
            day_start = self._clock().replace(hour=0, minute=0, second=0, microsecond=0)
            used = self.store.count_runs_since(agent.name, day_start.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
            if used >= quota:
                self.store.update_task(task.id, BLOCKED_QUOTA, error=f"dagquotum van {quota} runs bereikt")
                return self.store.get_task(task.id)

        run_id = self.store.start_run(task.id, agent.name)
        self.store.update_task(task.id, RUNNING)
        ctx = TaskContext(task=task, agent=agent.name, store=self.store, max_rounds=self.max_rounds)
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"agent-{agent.name}")
        try:
            future = pool.submit(agent.handle, ctx)
            try:
                result = future.result(timeout=self.task_timeout_s)
                json.dumps(result)           # een agent mag alleen JSON-resultaten teruggeven
            except FutureTimeout:
                # De thread kan niet gedood worden; agents moeten daarom zelf begrensd zijn.
                self.store.finish_run(run_id, TIMEOUT, "time-out")
                self.store.update_task(task.id, TIMEOUT, error=f"time-out na {self.task_timeout_s:g} s")
            except Exception as exc:         # noqa: BLE001 - elke agentfout wordt een gefaalde taak
                msg = f"{type(exc).__name__}: {exc}"[:1000]
                self.store.finish_run(run_id, FAILED, msg)
                self.store.update_task(task.id, FAILED, error=msg)
            else:
                self.store.finish_run(run_id, COMPLETED)
                self.store.update_task(task.id, COMPLETED, result=result)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return self.store.get_task(task.id)

    def run_pending(self) -> list[Task]:
        return [self.run(task_id) for task_id in self.store.pending_task_ids()]


__all__ = ["Agent", "Orchestrator", "TaskContext", "DiscussionLimit", "UnknownTaskType",
           "default_idempotency_key", "PENDING", "now_iso"]
