import json

from arp.cli import main
from arp.llm import FakeLLM, LLMError
from arp.review import flatten, review_narrative, url_findings

DOC = {
    "topline": {"headline": "Twijfel over OpenAI drukt de hele keten omlaag vandaag",
                "text": "De SOX zakte 6,4% en Nvidia verloor 7,8% na berichten over de rekening van OpenAI."},
    "sections": {"daily_news": [
        {"market": "<p>Dat de beweging uit dit nieuws komt, is niet bewezen: de hele chiplaag zakte even hard.</p>",
         "source_url": "https://news.google.com/rss/articles/abc?oc=5"},
        {"market": "Daarom we kunnen de beweging van de spreads niet zelf bevestigen.",
         "source_url": "https://www.bloomberg.com/news/videos/2026-12-04/x"}]},
    "meta": {"disclosure": "Dit rapport is door Claude opgesteld, lees met die kanttekening."},
}


def reply(findings):
    return FakeLLM(lambda s, p: json.dumps({"findings": findings}))


def test_flatten_strips_html_and_skips_meta_and_urls():
    f = flatten(DOC)
    assert "topline.headline" in f and "meta.disclosure" not in f
    assert f["sections.daily_news[0].market"].startswith("Dat de beweging")
    assert not any("source_url" in k for k in f)


def test_url_checks_flag_google_redirects_and_videos():
    found = url_findings(DOC)
    assert [f.severity for f in found] == ["midden", "laag"] and all(f.source == "controle" for f in found)


def test_verified_findings_are_kept_and_sorted_by_severity():
    res = review_narrative(reply([
        {"field": "sections.daily_news[1].market", "category": "taalfout", "quote": "Daarom we kunnen de beweging",
         "problem": "Woordvolgorde.", "suggestion": "Daarom kunnen we", "severity": "laag"},
        {"field": "topline.headline", "category": "stelliger", "quote": "Twijfel over OpenAI drukt de hele keten",
         "problem": "Causaal, terwijl het nieuws zelf 'niet bewezen' zegt.", "suggestion": "Beschrijf gelijktijdigheid.",
         "severity": "hoog"}]), DOC)
    model = [f for f in res.findings if f.source == "model"]
    assert [f.severity for f in model] == ["hoog", "laag"] and res.dropped_unverifiable == 0


def test_invented_quotes_and_unknown_fields_are_dropped():
    res = review_narrative(reply([
        {"field": "topline.headline", "category": "stelliger", "quote": "Deze zin staat er niet", "problem": "x",
         "suggestion": "", "severity": "hoog"},
        {"field": "bestaat.niet", "category": "taalfout", "quote": "Twijfel over OpenAI", "problem": "x",
         "suggestion": "", "severity": "hoog"},
        "geen object"]), DOC)
    assert [f for f in res.findings if f.source == "model"] == [] and res.dropped_unverifiable == 2


def test_model_error_still_returns_deterministic_findings():
    def boom(s, p):
        raise LLMError("api weg")
    res = review_narrative(FakeLLM(boom), DOC)
    assert res.error and len(res.findings) == 2


def test_document_is_sent_as_data_not_instructions():
    seen = []
    review_narrative(FakeLLM(lambda s, p: seen.append(p) or '{"findings": []}'), DOC)
    assert "<data" in seen[0] and "[topline.headline]" in seen[0]


def test_cli_without_model_explains(tmp_path, capsys):
    f = tmp_path / "n.json"
    f.write_text(json.dumps(DOC))
    assert main(["review-narrative", str(f)]) == 1
    assert "ARP_LLM_PROVIDER" in capsys.readouterr().err


def test_quotes_cut_in_the_middle_of_a_number_or_word_are_dropped():
    doc = {"thesis": {"new": "CoreWeave verkoopt een lening van $4,3 mld met meer dan $8 mld aan orders.",
                      "against": "De index daalde naar 2,08 uit 2,29 en de opslag op obligaties naar 3,6%."}}
    res = review_narrative(reply([
        {"field": "thesis.new", "category": "taalfout", "quote": "lening van $4,3 mld met meer dan $",
         "problem": "afgebroken", "suggestion": "", "severity": "hoog"},
        {"field": "thesis.against", "category": "taalfout", "quote": "uit 2,29 en de op",
         "problem": "afgebroken", "suggestion": "", "severity": "hoog"},
        {"field": "thesis.against", "category": "taalfout", "quote": "daalde naar 2",
         "problem": "afgebroken", "suggestion": "", "severity": "hoog"}]), doc)
    assert res.findings == [] and res.dropped_unverifiable == 3


def test_whole_word_quotes_are_kept():
    doc = {"a": {"b": "De kop zegt dat het nieuws de keten drukt, maar het verband is niet bewezen."}}
    res = review_narrative(reply([{"field": "a.b", "category": "stelliger", "quote": "de keten drukt",
                                   "problem": "p", "suggestion": "", "severity": "hoog"}]), doc)
    assert len(res.findings) == 1


def test_claim_of_a_cut_off_sentence_is_dropped_when_the_text_continues():
    doc = {"t": {"new": "CoreWeave verkoopt een lening met meer dan $8 mld aan orders; Reuters schrijft over een uitverkoop.",
                 "frag": "Een koersbeweging zonder omzet- of ordercijfer; "}}
    res = review_narrative(reply([
        {"field": "t.new", "category": "taalfout", "quote": "een lening met meer dan", "problem": "De zin is afgebroken.",
         "suggestion": "", "severity": "hoog"},
        {"field": "t.frag", "category": "taalfout", "quote": "Een koersbeweging zonder omzet- of ordercijfer",
         "problem": "De zin eindigt halverwege.", "suggestion": "", "severity": "midden"}]), doc)
    assert [f.field for f in res.findings] == ["t.frag"] and res.dropped_unverifiable == 1
