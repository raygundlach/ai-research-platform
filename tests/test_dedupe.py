import json

from arp.dedupe import merge_duplicates, normalize_title
from arp.llm import FakeLLM
from arp.wiring import cmd_news_events


def it(i, title, source, tier="reputable_secondary", score=5, entities=(), text="t"):
    return {"id": i, "title": title, "source": source, "url": f"https://x.test/{i}", "source_tier": tier,
            "score": score, "entities": list(entities), "published_at": "2026-12-04T10:00:00Z", "text": text}


def test_outlet_suffix_and_punctuation_are_ignored():
    assert normalize_title("SK Hynix drops $45 billion plan - Reuters") == normalize_title(
        "SK Hynix drops $45 billion plan - Nikkei Asia")


def test_same_story_from_two_outlets_is_merged_best_source_first():
    items = [it("a", "Nvidia delays quarterly filing after review - Reuters", "Reuters", score=5),
             it("b", "Nvidia delays quarterly filing after internal review - FT", "FT", tier="primary_official")]
    out = merge_duplicates(items)
    assert len(out) == 1 and out[0]["id"] == "b" and out[0]["also"][0]["id"] == "a"
    assert "Ook gemeld door: Reuters" in out[0]["text"]


def test_different_stories_are_kept_apart():
    items = [it("a", "Nvidia delays quarterly filing after review", "Reuters", entities=["NVDA"]),
             it("b", "Nvidia unveils new accelerator for data centers", "CNBC", entities=["NVDA"]),
             it("c", "TSMC invests $100 billion in Arizona expansion", "Reuters", entities=["TSM"])]
    assert len(merge_duplicates(items)) == 3


def test_short_headlines_are_never_merged():
    assert len(merge_duplicates([it("a", "Nvidia falls", "A"), it("b", "Nvidia falls", "B")])) == 2


def test_duplicates_are_marked_seen_so_they_never_return(store, tmp_path, capsys):
    d = tmp_path / "data" / "ai_report"
    d.mkdir(parents=True)

    def ev(title, outlet):
        return {"title": title, "url": "https://n.test/" + outlet, "outlet": outlet, "source_tier": "reputable_secondary",
                "entities": ["TSM"], "screening_score": 5, "core_report_candidate": True, "noise_filter": False,
                "published_at": "2026-12-04T10:00:00Z"}
    (d / "news_events.json").write_text(json.dumps({"events": [
        ev("TSMC to invest additional $100 billion in US - Reuters", "Reuters"),
        ev("TSMC to invest additional $100 billion in the US - CNBC", "CNBC")]}))
    calls = []

    def model(s, p):
        calls.append(p)
        return json.dumps({"relevant": True, "summary": "TSMC investeert.", "tickers": ["TSM"],
                           "sentiment": "positief", "claims": []})
    assert cmd_news_events(store, {}, FakeLLM(model), str(tmp_path), 20, False) == 0
    assert "1 verhalen na samenvoegen" in capsys.readouterr().out and len(calls) == 1
    assert cmd_news_events(store, {}, FakeLLM(model), str(tmp_path), 20, False) == 0
    assert "0 nieuw" in capsys.readouterr().out and len(calls) == 1
