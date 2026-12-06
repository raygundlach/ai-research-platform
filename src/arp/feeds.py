"""Nieuws ophalen uit vaste RSS/Atom-bronnen die de gebruiker zelf kiest (feeds.json).

Veiligheid: alleen https, korte time-out, maximale grootte, geen DOCTYPE/ENTITY (XML-bommen), HTML wordt uit de
tekst gehaald en alles blijft data voor de News Agent. Een kapotte bron geeft een fout in het resultaat, geen crash.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path

MAX_BYTES = 2_000_000
TIMEOUT_S = 15
TEXT_CHARS = 1500
USER_AGENT = "arp-news-fetcher/0.1"


class FeedError(Exception):
    pass


@dataclass
class FetchResult:
    items: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def load_sources(path: str | Path) -> list[dict]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out = []
    for s in raw if isinstance(raw, list) else []:
        if isinstance(s, dict) and isinstance(s.get("name"), str) and isinstance(s.get("url"), str):
            if not s["url"].startswith("https://"):
                raise FeedError(f"bron '{s['name']}': alleen https-adressen zijn toegestaan")
            out.append({"name": s["name"], "url": s["url"]})
    if not out:
        raise FeedError("geen geldige bronnen in het bestand (verwacht lijst met {name, url})")
    return out


def _download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise FeedError("bron is te groot")
    return data


def _plain(html: str | None) -> str:
    text = re.sub(r"<[^>]+>", " ", unescape(html or ""))
    return re.sub(r"\s+", " ", unescape(text)).strip()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(el: ET.Element, *names: str) -> str:
    for c in el:
        if _local(c.tag) in names and (c.text or "").strip():
            return c.text.strip()
    return ""


def _date(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        d = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def item_id(link: str) -> str:
    return hashlib.sha256(link.encode("utf-8")).hexdigest()[:16]


def parse_feed(data: bytes, source: str) -> list[dict]:
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        raise FeedError("DOCTYPE/ENTITY in feed geweigerd")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise FeedError(f"geen geldige XML: {exc}") from None
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        link = _child_text(el, "link")
        if not link:                                    # Atom: <link href="..."/>
            for c in el:
                if _local(c.tag) == "link" and c.get("href"):
                    link = c.get("href")
                    break
        title = _plain(_child_text(el, "title"))
        if not link.startswith("http") or not title:
            continue
        body = _child_text(el, "encoded", "content", "description", "summary")
        when = _date(_child_text(el, "pubDate", "published", "updated", "date"))
        items.append({"id": item_id(link), "title": title[:300], "source": source, "url": link,
                      "published_at": when.isoformat() if when else None,
                      "text": _plain(body)[:TEXT_CHARS] or title})
    return items


def fetch_all(sources: list[dict], *, max_age_hours: int = 48, downloader=_download,
              now: datetime | None = None) -> FetchResult:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max_age_hours)
    res, seen = FetchResult(), set()
    for s in sources:
        try:
            parsed = parse_feed(downloader(s["url"]), s["name"])
        except Exception as exc:                        # één kapotte bron stopt de rest niet
            res.errors.append(f"{s['name']}: {type(exc).__name__}: {str(exc)[:100]}")
            continue
        for it in parsed:
            when = _date(it["published_at"] or "")
            if it["id"] in seen or (when is not None and when < cutoff):
                continue
            seen.add(it["id"])
            res.items.append(it)
    res.items.sort(key=lambda i: i["published_at"] or "", reverse=True)
    return res
