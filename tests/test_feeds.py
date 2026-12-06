import json
from datetime import datetime, timezone

import pytest

from arp.feeds import FeedError, fetch_all, item_id, load_sources, parse_feed
from arp.llm import FakeLLM
from arp.wiring import cmd_fetch_news

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Nvidia verhoogt prognose</title><link>https://x.test/a</link>
<pubDate>Sat, 05 Dec 2026 10:00:00 GMT</pubDate><description>&lt;p&gt;Omzet &lt;b&gt;+38%&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title>Oud bericht</title><link>https://x.test/old</link><pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate></item>
<item><title>Zonder link</title></item>
</channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom bericht</title>
<link href="https://y.test/b"/><updated>2026-12-06T08:00:00Z</updated><summary>Tekst</summary></entry></feed>"""


def test_parse_rss_strips_html_and_skips_incomplete_items():
    items = parse_feed(RSS, "bron")
    assert [i["title"] for i in items] == ["Nvidia verhoogt prognose", "Oud bericht"]
    assert items[0]["text"] == "Omzet +38%" and items[0]["id"] == item_id("https://x.test/a")


def test_parse_atom():
    assert parse_feed(ATOM, "b")[0]["url"] == "https://y.test/b"


def test_xml_bomb_and_garbage_are_rejected():
    with pytest.raises(FeedError):
        parse_feed(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss/>', "b")
    with pytest.raises(FeedError):
        parse_feed(b"geen xml", "b")


def test_fetch_all_filters_age_dedupes_and_survives_broken_source():
    def dl(url):
        if "kapot" in url:
            raise OSError("down")
        return RSS if "rss" in url else ATOM
    res = fetch_all([{"name": "r", "url": "https://rss.test"}, {"name": "r2", "url": "https://rss.test/2"},
                     {"name": "a", "url": "https://atom.test"}, {"name": "k", "url": "https://kapot.test"}],
                    downloader=dl, now=NOW)
    assert [i["title"] for i in res.items] == ["Atom bericht", "Nvidia verhoogt prognose"]   # oud + dubbel weg
    assert len(res.errors) == 1 and res.errors[0].startswith("k:")


def test_sources_must_be_https(tmp_path):
    f = tmp_path / "f.json"
    f.write_text(json.dumps([{"name": "a", "url": "http://x.test/feed"}]))
    with pytest.raises(FeedError, match="https"):
        load_sources(f)
    f.write_text("[]")
    with pytest.raises(FeedError):
        load_sources(f)


def test_cmd_fetch_news_processes_only_new_items(store, tmp_path, capsys):
    f = tmp_path / "feeds.json"
    f.write_text(json.dumps([{"name": "bron", "url": "https://atom.test"}]))
    calls = []

    def model(system, prompt):
        calls.append(1)
        return json.dumps({"relevant": True, "summary": "Atom bericht samengevat.", "tickers": [],
                           "sentiment": "neutraal", "claims": []})
    dl = lambda url: ATOM
    assert cmd_fetch_news(store, {}, FakeLLM(model), str(f), False, max_age_hours=24 * 3650, downloader=dl) == 0
    out = capsys.readouterr().out
    assert "1 nieuw" in out and "https://y.test/b" in out and calls
    n = len(calls)
    assert cmd_fetch_news(store, {}, FakeLLM(model), str(f), False, max_age_hours=24 * 3650, downloader=dl) == 0
    assert "0 nieuw" in capsys.readouterr().out and len(calls) == n          # tweede run: geen modelaanroep


def test_cmd_fetch_news_bad_sources_file(store, tmp_path, capsys):
    assert cmd_fetch_news(store, {}, FakeLLM(lambda s, p: "{}"), str(tmp_path / "ontbreekt.json"), False) == 1
