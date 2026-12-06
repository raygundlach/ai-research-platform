import json

import pytest

from arp.events import event_to_item, load_event_items
from arp.llm import FakeLLM
from arp.wiring import cmd_news_events


def ev(title, score=5, core=True, noise=False, url=None, **kw):
    return {"title": title, "url": url or f"https://n.test/{title.replace(' ', '-')}", "outlet": "Bloomberg",
            "source_tier": "reputable_secondary", "requires_primary_verification": True, "entities": ["NVDA"],
            "themes": ["compute"], "published_at": "2026-12-04T10:00:00Z", "screening_score": score,
            "core_report_candidate": core, "noise_filter": noise,
            "market_reactions": [{"symbol": "NVDA", "date": "2026-12-04", "return_1d_pct": -7.76,
                                  "benchmark": "SOX", "relative_pct_point": -1.36}], **kw}


def write(tmp_path, events):
    d = tmp_path / "data" / "ai_report"
    d.mkdir(parents=True)
    (d / "news_events.json").write_text(json.dumps({"events": events}))
    return str(tmp_path)


def test_event_becomes_item_with_metadata_as_text():
    it = event_to_item(ev("Nvidia daalt"))
    assert "Kop: Nvidia daalt" in it["text"] and "nog te verifiëren" in it["text"]
    assert "NVDA 2026-12-04: -7.76%" in it["text"] and it["source_tier"] == "reputable_secondary"


def test_invalid_events_are_dropped():
    assert event_to_item({"title": "x", "url": "javascript:alert(1)"}) is None
    assert event_to_item({"title": "", "url": "https://a.test"}) is None


def test_load_filters_noise_and_non_core_and_sorts_by_score(tmp_path):
    root = write(tmp_path, [ev("laag", 3), ev("ruis", 9, noise=True), ev("niet kern", 9, core=False),
                            ev("hoog", 12), ev("laag", 3)])
    items = load_event_items(f"{root}/data/ai_report/news_events.json")
    assert [i["title"] for i in items] == ["hoog", "laag"]


def test_bad_file_is_reported(store, tmp_path, capsys):
    assert cmd_news_events(store, {}, FakeLLM(lambda s, p: "{}"), str(tmp_path), 20, False) == 1
    assert "geen news_events.json" in capsys.readouterr().out
    d = tmp_path / "data" / "ai_report"
    d.mkdir(parents=True)
    (d / "news_events.json").write_text("{kapot")
    assert cmd_news_events(store, {}, FakeLLM(lambda s, p: "{}"), str(tmp_path), 20, False) == 1
    assert "onbruikbaar" in capsys.readouterr().out


def test_cmd_news_events_respects_top_and_does_not_repeat(store, tmp_path, capsys):
    root = write(tmp_path, [ev("een", 9), ev("twee", 8), ev("drie", 7)])
    calls = []

    def model(system, prompt):
        calls.append(prompt)
        return json.dumps({"relevant": True, "summary": "Samenvatting.", "tickers": ["NVDA"],
                           "sentiment": "negatief", "claims": []})
    assert cmd_news_events(store, {}, FakeLLM(model), root, 2, False) == 0
    assert "2 naar de News Agent" in capsys.readouterr().out and len(calls) == 2
    assert cmd_news_events(store, {}, FakeLLM(model), root, 2, False) == 0      # volgende run: alleen 'drie'
    assert "1 nieuw" in capsys.readouterr().out and len(calls) == 3
