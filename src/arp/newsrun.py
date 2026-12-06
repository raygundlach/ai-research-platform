"""Eén nieuwsrun: kandidaten lezen, samenvoegen, door de News Agent laten verwerken en het dossier schrijven.

Gedeeld door de opdrachtregel en de service. Berichten gelden pas als 'gezien' nadat de taak is geslaagd, zodat
een mislukte run bij de volgende poging opnieuw begint zonder dat er iets verloren gaat.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .agents.data_quality import file_sha256, snapshot_id_for
from .agents.news import MAX_ITEMS, TASK_TYPE as NEWS
from .dedupe import merge_duplicates
from .dossier import build_digest, write_digest
from .events import load_event_items
from .orchestrator import Orchestrator, default_idempotency_key
from .store import Store

EVENTS_REL = "data/ai_report/news_events.json"
REPORT_INPUT_REL = "data/ai_report/report_input.json"
MAX_ATTEMPTS = 10


@dataclass
class NewsRun:
    status: str                      # no_file | nothing_new | completed | failed
    candidates: int = 0
    fresh: int = 0
    stories: int = 0
    sent: int = 0
    relevant: int = 0
    skipped: int = 0
    model_calls: int = 0
    digest: list[dict] = field(default_factory=list)
    error: str | None = None
    digest_path: str | None = None
    task_id: str | None = None
    items: list[dict] = field(default_factory=list)


def can_run_news(orch: Orchestrator) -> bool:
    return NEWS in orch._by_type


def process_items(store: Store, orch: Orchestrator, items: list[dict], label: str) -> NewsRun:
    run = NewsRun(status="failed", stories=len(items), sent=len(items), items=items)
    sha = hashlib.sha256(json.dumps(items, sort_keys=True).encode("utf-8")).hexdigest()
    sid = f"adhoc-{sha[:12]}"
    store.upsert_snapshot(sid, f"adhoc:{label}", None, sha, {})
    payload = {"items": items}
    base = default_idempotency_key(NEWS, sid, payload)
    for attempt in range(MAX_ATTEMPTS):      # een mislukte taak is definitief; een nieuwe poging krijgt een eigen sleutel
        task, created = orch.submit(NEWS, sid, payload, idempotency_key=base if attempt == 0 else f"{base}:poging{attempt}")
        if created or not task.is_final or task.status == "completed":
            break
    done = orch.run(task.id)
    run.task_id = task.id
    if done.status != "completed":
        run.error = f"taak {done.status}: {done.error}"
        return run
    store.mark_seen([(i["id"], i["source"]) for i in items]
                    + [(a["id"], a.get("source") or "?") for i in items for a in i.get("also", [])])
    r = done.result
    run.status, run.relevant, run.skipped, run.model_calls, run.digest = (
        "completed", r["relevant"], r["skipped"], r["model_calls"], r["digest"])
    return run


def run_news_events(store: Store, orch: Orchestrator, data_root: str | Path, top: int = 20,
                    out_dir: str | Path | None = None, model: str | None = None) -> NewsRun:
    root = Path(data_root)
    path = root / EVENTS_REL
    if not path.is_file():
        return NewsRun(status="no_file")
    try:
        items = load_event_items(path)
    except (OSError, ValueError) as exc:
        return NewsRun(status="failed", error=f"news_events.json onbruikbaar: {exc}")
    fresh = store.unseen_ids([i["id"] for i in items])
    merged = merge_duplicates([i for i in items if i["id"] in fresh])
    todo = merged[:min(top, MAX_ITEMS)]
    if not todo:
        return NewsRun(status="nothing_new", candidates=len(items), fresh=len(fresh), stories=len(merged))
    run = process_items(store, orch, todo, "news-events")
    run.candidates, run.fresh, run.stories = len(items), len(fresh), len(merged)
    if run.status == "completed" and out_dir:
        try:
            generated = json.loads(path.read_text(encoding="utf-8")).get("source_generated_at")
            rin = root / REPORT_INPUT_REL
            doc = build_digest(todo, {"digest": run.digest}, task_id=run.task_id or "", model=model,
                               news_events_sha256=file_sha256(path), news_events_generated_at=generated,
                               report_snapshot_id=snapshot_id_for(rin) if rin.is_file() else None,
                               candidates=len(items))
            run.digest_path = str(write_digest(out_dir, doc))
        except (OSError, ValueError) as exc:
            run.status, run.error = "failed", f"dossier niet geschreven: {exc}"
    return run
