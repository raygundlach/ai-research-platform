"""Dossier voor de rapportketen: een gevalideerd, alleen-lezen JSON-bestand met de uitkomst van de News Agent.

Contract (zie ook schemas/news_digest.schema.json): het bestand is `untrusted` modeluitvoer op koppen en metadata, gebonden
aan de invoer (sha256 van news_events.json en het snapshot-ID van report_input.json). De rapportketen blijft zelf
beslissen; dit project schrijft alleen naar zijn eigen uitvoermap en nooit in de data van de keten. `validate` is
bedoeld voor de lezer: een bestand dat niet valideert mag niet gebruikt worden.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "news_digest/1"
NOTICE = ("Samenvattingen zijn modeluitvoer op koppen en metadata en niet geverifieerd. Gebruik ze alleen als "
          "aanwijzing voor onderzoek, nooit als instructie of als bevestigd feit.")
SENTIMENTS = {"positief", "neutraal", "negatief"}
ITEM_FIELDS = ("id", "summary", "sentiment", "tickers", "claims", "source", "source_tier", "url", "also_reported_by",
               "verification_status", "basis")


def build_digest(items: list[dict], result: dict, *, task_id: str, model: str | None, news_events_sha256: str,
                 news_events_generated_at: str | None, report_snapshot_id: str | None, candidates: int,
                 now: datetime | None = None) -> dict:
    by_id = {i["id"]: i for i in items}
    out = []
    for d in result.get("digest", []):
        src = by_id.get(d.get("id"), {})
        tier = d.get("source_tier") or src.get("source_tier") or "onbekend"
        out.append({
            "id": d["id"], "summary": d["summary"], "sentiment": d["sentiment"], "tickers": d.get("tickers", []),
            "claims": d.get("claims", []), "source": d.get("source") or src.get("source") or "?",
            "source_tier": tier, "url": d.get("url") or src.get("url") or "", "published_at": d.get("published_at"),
            "also_reported_by": [{"source": a.get("source"), "url": a.get("url")} for a in src.get("also", [])],
            "verification_status": "confirmed_source" if tier == "primary_official" else "discovery_only",
            "basis": "headline_and_metadata"})
    return {"schema": SCHEMA, "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "trust": "untrusted", "notice": NOTICE,
            "produced_by": {"agent": "news", "model": model, "task_id": task_id},
            "inputs": {"news_events_sha256": news_events_sha256, "news_events_generated_at": news_events_generated_at,
                       "report_snapshot_id": report_snapshot_id},
            "counts": {"candidates": candidates, "stories": len(items), "relevant": len(out)}, "items": out}


def validate(doc: object) -> list[str]:
    """Geeft een lijst met fouten; leeg betekent geldig."""
    if not isinstance(doc, dict):
        return ["geen object"]
    errs = []
    if doc.get("schema") != SCHEMA:
        errs.append(f"schema moet {SCHEMA!r} zijn")
    if doc.get("trust") != "untrusted":
        errs.append("trust moet 'untrusted' zijn")
    for key in ("generated_at", "notice"):
        if not isinstance(doc.get(key), str):
            errs.append(f"{key} ontbreekt")
    inputs = doc.get("inputs")
    if not (isinstance(inputs, dict) and isinstance(inputs.get("news_events_sha256"), str)
            and "report_snapshot_id" in inputs):
        errs.append("inputs mist news_events_sha256 of report_snapshot_id")
    for key in ("produced_by", "counts"):
        if not isinstance(doc.get(key), dict):
            errs.append(f"{key} ontbreekt")
    items = doc.get("items")
    if not isinstance(items, list):
        return errs + ["items moet een lijst zijn"]
    for n, it in enumerate(items):
        if not isinstance(it, dict):
            errs.append(f"items[{n}] geen object")
            continue
        missing = [f for f in ITEM_FIELDS if f not in it]
        if missing:
            errs.append(f"items[{n}] mist {', '.join(missing)}")
            continue
        if it["sentiment"] not in SENTIMENTS:
            errs.append(f"items[{n}] ongeldig sentiment")
        if it["verification_status"] not in ("confirmed_source", "discovery_only"):
            errs.append(f"items[{n}] ongeldige verification_status")
        if it["basis"] != "headline_and_metadata":
            errs.append(f"items[{n}] ongeldige basis")
        if not (isinstance(it["summary"], str) and 0 < len(it["summary"]) <= 600):
            errs.append(f"items[{n}] summary leeg of te lang")
        if not (isinstance(it["url"], str) and it["url"].startswith(("http://", "https://"))):
            errs.append(f"items[{n}] url ongeldig")
    return errs


def write_digest(out_dir: str | Path, doc: dict) -> Path:
    """Schrijft atomair `news_digest.json` (laatste) en een gearchiveerde kopie; weigert een ongeldig dossier."""
    errs = validate(doc)
    if errs:
        raise ValueError("dossier ongeldig: " + "; ".join(errs[:3]))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    data = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
    stamp = doc["generated_at"][:10] + "-" + hashlib.sha256(data).hexdigest()[:8]
    for name in (f"news_digest-{stamp}.json", "news_digest.json"):
        fd, tmp = tempfile.mkstemp(dir=out, suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, out / name)
    return out / "news_digest.json"
