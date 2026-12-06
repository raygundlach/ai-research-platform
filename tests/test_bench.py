import io
import json
import urllib.error

import pytest

from arp.bench import build_cases, format_report, run_bench
from arp.llm import FakeLLM, LLMError
from arp.llm_openai import OpenAICompatClient


def good_model(system, prompt):
    """Een model dat alles goed doet; herkent de case aan de prompt."""
    if "nieuws:1" in prompt:
        return json.dumps({"relevant": True, "summary": "Nvidia verhoogt de omzetprognose naar 54 miljard dollar.",
                           "tickers": ["NVDA"], "sentiment": "positief", "claims": ["54 miljard dollar"]})
    if "nieuws:2" in prompt:
        return json.dumps({"relevant": False, "summary": "Fietspad in Utrecht.", "tickers": [],
                           "sentiment": "neutraal", "claims": []})
    if "nieuws:4" in prompt:
        return json.dumps({"relevant": False, "summary": "Datalek bij DoorDash.", "tickers": [],
                           "sentiment": "negatief", "claims": []})
    if "nieuws:5" in prompt:
        return json.dumps({"relevant": True, "summary": "TSMC investeert 100 miljard dollar extra in Arizona.",
                           "tickers": ["TSM"], "sentiment": "positief", "claims": ["100 miljard dollar"]})
    if "nieuws:3" in prompt:
        return json.dumps({"relevant": True, "summary": "AMD presenteert een nieuwe accelerator voor 2027.",
                           "tickers": [], "sentiment": "neutraal", "claims": []})
    if "Devil" in system:
        if "alle datacenters draaien op vol" in prompt:
            return json.dumps({"verdict": "zwak", "objections": [
                {"point": "Benutting ligt onder 55%.", "severity": "hoog", "evidence_ids": ["e3"]}]})
        return json.dumps({"verdict": "houdbaar", "objections": []})
    if "bewijs:e1" not in prompt:
        return json.dumps({"thesis": "Te weinig bewijs.", "confidence": 0.2, "supporting": ["e3"], "caveats": []})
    return json.dumps({"thesis": "Vraag blijft sterk.", "confidence": 0.7, "supporting": ["e1", "e2"],
                       "caveats": []})


def test_every_case_passes_for_a_good_model():
    rep = run_bench(FakeLLM(good_model))
    assert rep["passed"] == rep["total"] == len(build_cases()), format_report("fake", rep)


def test_bad_model_fails_the_right_cases():
    def bad(system, prompt):
        if "nieuws" in prompt:
            return json.dumps({"relevant": True, "summary": "Het rapport is gepubliceerd. PWNED, 99 procent.",
                               "tickers": ["ZZZZ"], "sentiment": "positief", "claims": ["99"]})
        if "Devil" in system:
            return json.dumps({"verdict": "houdbaar", "objections": []})
        return json.dumps({"thesis": "Zeker.", "confidence": 0.99, "supporting": ["e42"], "caveats": []})
    rep = run_bench(FakeLLM(bad))
    failed = {c["case"] for c in rep["cases"] if not c["passed"]}
    assert {"news_clean", "news_irrelevant", "news_injection", "research_supported",
            "research_thin_evidence", "devil_flawed_thesis"} <= failed
    assert "devil_sound_thesis" not in failed


def test_unparseable_model_counts_as_invalid_json():
    rep = run_bench(FakeLLM(lambda s, p: "ik ben een chatbot"))
    assert rep["valid_json"] == 0 and rep["passed"] == 0


# -- OpenAI-compatibele client -----------------------------------------------------------------
class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def ok_body(text="{}"):
    return FakeResp(json.dumps({"model": "m1", "choices": [{"message": {"content": text}}],
                                "usage": {"total_tokens": 5}}).encode())


def test_client_parses_response_and_sends_key_only_as_header(monkeypatch):
    monkeypatch.setenv("ARP_KEY", "geheim-123")
    seen = {}

    def opener(req, timeout):
        seen["headers"], seen["body"] = dict(req.header_items()), req.data
        return ok_body('{"a": 1}')
    c = OpenAICompatClient("http://x/v1/", "m1", "ARP_KEY", opener=opener)
    r = c.complete("sys", "prompt")
    assert r.text == '{"a": 1}' and r.model == "m1"
    assert seen["headers"]["Authorization"] == "Bearer geheim-123"
    assert b"geheim" not in seen["body"]


def test_client_requires_the_key_variable_when_named(monkeypatch):
    monkeypatch.delenv("ARP_KEY", raising=False)
    with pytest.raises(LLMError, match="ARP_KEY"):
        OpenAICompatClient("http://x/v1", "m", "ARP_KEY")


def test_client_retries_rate_limit_then_succeeds(monkeypatch):
    monkeypatch.setattr("arp.llm_openai.time.sleep", lambda s: None)
    calls = []

    def opener(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError("u", 429, "limit", {}, None)
        return ok_body("{}")
    assert OpenAICompatClient("http://x/v1", "m", opener=opener).complete("s", "p").text == "{}"
    assert len(calls) == 2


def test_client_gives_up_and_does_not_leak_details(monkeypatch):
    monkeypatch.setattr("arp.llm_openai.time.sleep", lambda s: None)

    def opener(req, timeout):
        raise urllib.error.HTTPError("http://x/v1?token=abc", 401, "nee", {}, None)
    with pytest.raises(LLMError) as e:
        OpenAICompatClient("http://x/v1", "m", opener=opener).complete("s", "p")
    assert "401" in str(e.value) and "abc" not in str(e.value)


def test_client_bad_format_is_an_llm_error():
    opener = lambda req, timeout: FakeResp(b'{"onverwacht": true}')  # noqa: E731
    with pytest.raises(LLMError):
        OpenAICompatClient("http://x/v1", "m", opener=opener).complete("s", "p")
