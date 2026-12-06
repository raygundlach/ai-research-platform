"""Voegt berichten over hetzelfde verhaal samen, vóór het (betaalde) model, zodat elk verhaal één keer verwerkt wordt.

Deterministisch en zonder model: koppen worden genormaliseerd (bronnaam achter de kop, leestekens en stopwoorden
weg) en vergeleken op overlap van woorden. Twee berichten horen bij elkaar als hun koppen sterk overlappen, of
iets minder sterk als ze dezelfde bedrijven noemen. De beste bron (hoogste niveau, dan score) blijft de vertegenwoordiger;
de andere bronnen worden als 'ook gemeld door' bewaard.
"""
from __future__ import annotations

import re

STOP = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "as", "at", "by", "with", "is", "are", "its",
        "it", "after", "over", "says", "say", "new", "from", "that", "this", "be", "has", "have", "will", "into",
        "than", "more", "amid", "about", "up", "out", "how", "why", "what", "de", "het", "een", "van", "op", "en"}
TIER_RANK = {"primary_official": 3, "reputable_secondary": 2, "other_discovery": 1}
STRICT, WITH_SHARED_ENTITY = 0.6, 0.34


def normalize_title(title: str) -> frozenset[str]:
    t = re.sub(r"\s[-|–—]\s[^-|–—]{2,40}$", "", title.strip())          # " - Bloomberg" achter de kop
    words = re.findall(r"[a-z0-9$%.]+", t.lower())
    return frozenset(w.strip(".") for w in words if w.strip(".") and w.strip(".") not in STOP and len(w) > 1)


def _similar(a: set | frozenset, b: set | frozenset) -> float:
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def same_story(a: dict, b: dict) -> bool:
    ta, tb = a["_tokens"], b["_tokens"]
    if min(len(ta), len(tb)) < 3:
        return False
    sim = _similar(ta, tb)
    if sim >= STRICT:
        return True
    return sim >= WITH_SHARED_ENTITY and bool(a["_entities"] & b["_entities"]) and len(ta & tb) >= 3


def _rank(i: dict) -> tuple:
    return (TIER_RANK.get(i.get("source_tier"), 0), i.get("score") or 0, i.get("published_at") or "")


def merge_duplicates(items: list[dict]) -> list[dict]:
    """Geeft per verhaal één item terug met 'also': de overige berichten ({source, url, id}). Volgorde van de beste eerst."""
    work = []
    for it in items:
        w = dict(it)
        w["_tokens"] = normalize_title(it.get("title", ""))
        w["_entities"] = frozenset(it.get("entities") or [])
        work.append(w)
    work.sort(key=_rank, reverse=True)
    clusters: list[dict] = []
    for w in work:
        for c in clusters:
            if same_story(c, w):
                c["also"].append({"id": w["id"], "source": w.get("source"), "url": w.get("url")})
                c["_tokens"] = c["_tokens"] | w["_tokens"] if len(c["_tokens"] | w["_tokens"]) <= 14 else c["_tokens"]
                break
        else:
            w["also"] = []
            clusters.append(w)
    out = []
    for c in clusters:
        c.pop("_tokens"), c.pop("_entities")
        if c["also"]:
            names = sorted({str(a["source"]) for a in c["also"] if a.get("source")} - {str(c.get("source"))})
            if names:
                c["text"] = f"{c.get('text', '')}\nOok gemeld door: {', '.join(names[:6])}".strip()
        out.append(c)
    return out
