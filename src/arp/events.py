"""Leest de dagelijkse nieuwskandidaten van het marktrapport (data/ai_report/news_events.json) als News Agent-invoer.

Het rapport verzamelt en scoort het nieuws zelf; dit project leest alleen de alleen-lezen kopie. Het bestand bevat
koppen en metadata, geen artikeltekst. Alles blijft data: niet-officiële bronnen zijn 'discovery only' en worden
ook zo doorgegeven.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def _fmt_reaction(r: dict) -> str | None:
    try:
        return (f"{r['symbol']} {r['date']}: {r['return_1d_pct']:+.2f}% "
                f"(t.o.v. {r.get('benchmark', '?')} {r.get('relative_pct_point', 0):+.2f} pp)")
    except (KeyError, TypeError, ValueError):
        return None


def event_to_item(e: dict) -> dict | None:
    url, title = e.get("url"), e.get("title")
    if not isinstance(url, str) or not url.startswith("http") or not isinstance(title, str) or not title.strip():
        return None
    tier = e.get("source_tier") or "onbekend"
    lines = [f"Kop: {title.strip()[:300]}",
             f"Bron: {e.get('outlet') or e.get('source_name') or e.get('domain') or '?'} (niveau: {tier}, "
             f"{'nog te verifiëren' if e.get('requires_primary_verification') else 'officiële bron'})"]
    if e.get("entities"):
        lines.append("Bedrijven: " + ", ".join(str(x) for x in e["entities"][:8]))
    if e.get("themes"):
        lines.append("Thema's: " + ", ".join(str(x) for x in e["themes"][:6]))
    reactions = [r for r in (_fmt_reaction(x) for x in (e.get("market_reactions") or [])[:3]) if r]
    if reactions:
        lines.append("Koersreactie: " + "; ".join(reactions))
    return {"id": hashlib.sha256(url.encode("utf-8")).hexdigest()[:16], "title": title.strip()[:300],
            "source": str(e.get("outlet") or e.get("source_name") or e.get("domain") or "rapport")[:60],
            "url": url, "published_at": e.get("published_at"), "source_tier": tier,
            "entities": [str(x) for x in (e.get("entities") or [])][:8], "score": e.get("screening_score") or 0, "text": "\n".join(lines)}


def load_event_items(path: str | Path) -> list[dict]:
    """Kern-kandidaten zonder ruis, hoogste score eerst (daarna nieuwste)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    events = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(events, list):
        raise ValueError("verwacht een object met een lijst 'events'")
    items, seen = [], set()
    for e in events:
        if not isinstance(e, dict) or e.get("noise_filter") or not e.get("core_report_candidate"):
            continue
        it = event_to_item(e)
        if it and it["id"] not in seen:
            seen.add(it["id"])
            items.append(it)
    items.sort(key=lambda i: (i["score"], i["published_at"] or ""), reverse=True)
    return items
