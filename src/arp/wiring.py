"""Bedrading van orchestrator, agents en modellen, plus de opdrachtregel-handlers voor nieuws en debat."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping

from .agents.data_quality import DataQualityAgent
from .agents.news import MAX_ITEMS, TASK_TYPE as NEWS, NewsAgent
from .agents.research import DevilsAdvocateAgent, ResearchAgent
from .debate import run_debate
from .dedupe import merge_duplicates
from .newsrun import NewsRun, process_items, run_news_events
from .feeds import FeedError, fetch_all, load_sources
from .llm import LLMClient
from .llm_anthropic import parse_quota
from .notify import build_notifiers, dispatch
from .orchestrator import Orchestrator
from .store import Store


def build_orchestrator(store: Store, env: Mapping[str, str], data_root: str | None = None,
                       llm: LLMClient | None = None) -> Orchestrator:
    """Data Quality draait altijd; de modelagents alleen als er een model is ingesteld. Dagquota gelden per agent."""
    orch = Orchestrator(store, daily_quota=parse_quota(env))
    orch.register(DataQualityAgent(data_root=data_root))
    if llm is not None:
        orch.register(NewsAgent(llm))
        orch.register(ResearchAgent(llm))
        orch.register(DevilsAdvocateAgent(llm))
    return orch


def adhoc_snapshot(store: Store, path: str | Path, label: str) -> str:
    """Losse invoer (nieuws, bewijs) krijgt een eigen snapshot-ID op basis van de inhoud."""
    sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    sid = f"adhoc-{sha[:12]}"
    store.upsert_snapshot(sid, f"adhoc:{label}", None, sha, {})
    return sid


def _notify(store: Store, env: Mapping[str, str]) -> int:
    since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return dispatch(store, build_notifiers(env), since)


def cmd_news(store: Store, env: Mapping[str, str], llm: LLMClient, items_path: str, notify: bool) -> int:
    sid = adhoc_snapshot(store, items_path, "news")
    items = json.loads(Path(items_path).read_text(encoding="utf-8"))
    orch = build_orchestrator(store, env, llm=llm)
    task, _ = orch.submit(NEWS, sid, {"items": items})
    done = orch.run(task.id)
    if done.status != "completed":
        print(f"taak {done.status}: {done.error}")
        return 1
    r = done.result
    print(f"{r['received']} berichten, {r['relevant']} relevant, {r['skipped']} overgeslagen, "
          f"{r['model_calls']} modelaanroepen")
    for d in r["digest"]:
        print(f"- [{d['sentiment']}] {d['summary']}")
    if notify:
        _notify(store, env)
    return 0


def cmd_fetch_news(store: Store, env: Mapping[str, str], llm: LLMClient, feeds_path: str, notify: bool,
                   max_age_hours: int = 48, downloader=None) -> int:
    """Haalt nieuws op uit de vaste bronnen, laat de News Agent alleen nieuwe berichten (max. MAX_ITEMS) verwerken."""
    try:
        sources = load_sources(feeds_path)
    except (FeedError, OSError, ValueError) as exc:
        print(f"bronnen onbruikbaar: {exc}")
        return 1
    kw = {"downloader": downloader} if downloader else {}
    fetched = fetch_all(sources, max_age_hours=max_age_hours, **kw)
    for e in fetched.errors:
        print(f"bron mislukt: {e}")
    fresh = store.unseen_ids([i["id"] for i in fetched.items])
    merged = merge_duplicates([i for i in fetched.items if i["id"] in fresh])
    items = merged[:MAX_ITEMS]
    print(f"{len(fetched.items)} berichten opgehaald, {len(fresh)} nieuw, {len(merged)} verhalen na samenvoegen, "
          f"{len(items)} naar de News Agent")
    if not items:
        return 1 if fetched.errors and not fetched.items else 0
    return _process_items(store, env, llm, items, "news-feeds", notify)


def _report(run: NewsRun, notify_fn) -> int:
    if run.status == "failed":
        print(run.error)
        return 1
    print(f"{run.relevant} relevant, {run.skipped} overgeslagen, {run.model_calls} modelaanroepen")
    by_id = {i["id"]: i for i in run.items}
    for d in run.digest:
        src = by_id.get(d.get("id"), {})
        extra = f" +{len(src['also'])} bronnen" if src.get("also") else ""
        print(f"- [{d['sentiment']}] {d['summary']} ({src.get('source', '?')}{extra}: {src.get('url', '')})")
    if run.digest_path:
        print(f"dossier: {run.digest_path}")
    notify_fn()
    return 0


def _process_items(store: Store, env: Mapping[str, str], llm: LLMClient, items: list[dict], label: str,
                   notify: bool) -> int:
    run = process_items(store, build_orchestrator(store, env, llm=llm), items, label)
    return _report(run, (lambda: _notify(store, env)) if notify else (lambda: None))


def cmd_news_events(store: Store, env: Mapping[str, str], llm: LLMClient, data_root: str, top: int,
                    notify: bool) -> int:
    """News Agent op de dagelijkse kandidaten van het rapport (alleen-lezen kopie in data_root); schrijft het dossier."""
    orch = build_orchestrator(store, env, llm=llm)
    run = run_news_events(store, orch, data_root, top, out_dir=env.get("ARP_OUTPUT_DIR", "dossier"),
                          model=getattr(llm, "model", None))
    if run.status == "no_file":
        print(f"geen news_events.json onder {data_root}")
        return 1
    print(f"{run.candidates} kandidaten in het rapport, {run.fresh} nieuw, {run.stories} verhalen na samenvoegen, "
          f"{run.sent} naar de News Agent")
    if run.status == "nothing_new":
        return 0
    return _report(run, (lambda: _notify(store, env)) if notify else (lambda: None))


def cmd_debate(store: Store, env: Mapping[str, str], llm: LLMClient, question: str, evidence_path: str,
               notify: bool) -> int:
    sid = adhoc_snapshot(store, evidence_path, "debate")
    evidence = json.loads(Path(evidence_path).read_text(encoding="utf-8"))
    orch = build_orchestrator(store, env, llm=llm)
    res = run_debate(orch, sid, question, evidence)
    print(f"Status: {res.status} na {res.rounds} ronde(s), zekerheid {res.confidence}")
    if res.thesis:
        print(f"Stelling: {res.thesis}")
    for o in res.open_objections:
        print(f"- [{o['severity']}] {o['point']}")
    if res.error:
        print(f"Fout: {res.error}")
    if notify:
        _notify(store, env)
    return 0 if res.status != "mislukt" else 1
