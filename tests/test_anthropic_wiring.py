import json
from types import SimpleNamespace as NS

import pytest

from arp.cli import main
from arp.llm import FakeLLM, LLMError
from arp.llm_anthropic import AnthropicLLM, build_llm, estimate_cost_usd, parse_quota
from arp.orchestrator import UnknownTaskType
from arp.wiring import build_orchestrator, cmd_debate, cmd_news


class FakeMessages:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return self.reply


def reply(text='{"ok": true}', stop="end_turn", inp=1000, out=1000, extra_blocks=()):
    blocks = [*extra_blocks, NS(type="text", text=text)]
    return NS(content=blocks, stop_reason=stop, usage=NS(input_tokens=inp, output_tokens=out))


def llm_with(messages):
    return AnthropicLLM(client=NS(messages=messages))


# -- AnthropicLLM ----------------------------------------------------------------------------------
def test_request_shape_uses_haiku_low_effort_and_no_sampling_params():
    m = FakeMessages(reply())
    r = llm_with(m).complete("SYS", "PROMPT", max_tokens=600)
    kw = m.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and kw["output_config"] == {"effort": "low"}
    assert kw["system"] == "SYS" and kw["messages"] == [{"role": "user", "content": "PROMPT"}]
    assert kw["max_tokens"] == 2048                       # ruimte voor thinking boven de gevraagde 600
    assert not {"temperature", "top_p", "top_k", "thinking"} & set(kw)
    assert r.text == '{"ok": true}' and r.usage == {"input_tokens": 1000, "output_tokens": 1000}


def test_only_text_blocks_are_returned():
    r = llm_with(FakeMessages(reply("antwoord", extra_blocks=[NS(type="thinking", thinking="geheim")]))).complete("s", "p")
    assert r.text == "antwoord"


def test_cost_estimate_and_running_total():
    llm = llm_with(FakeMessages(reply()))
    llm.complete("s", "p")
    llm.complete("s", "p")
    assert estimate_cost_usd("claude-haiku-5-5", {"input_tokens": 1000, "output_tokens": 1000}) == pytest.approx(0.0006)
    assert llm.total_cost_usd() == pytest.approx(0.0012)
    assert estimate_cost_usd("onbekend-model", {"input_tokens": 1}) is None


def test_refusal_is_an_error():
    with pytest.raises(LLMError, match="refusal"):
        llm_with(FakeMessages(reply(stop="refusal"))).complete("s", "p")


def test_api_errors_do_not_leak_details():
    err = RuntimeError("sleutel sk-ant-GEHEIM in verzoek")
    err.status_code = 429
    with pytest.raises(LLMError) as e:
        llm_with(FakeMessages(error=err)).complete("s", "p")
    assert "RuntimeError" in str(e.value) and "429" in str(e.value) and "GEHEIM" not in str(e.value)


# -- configuratie ----------------------------------------------------------------------------------
def test_build_llm_requires_explicit_provider_and_key(monkeypatch):
    assert build_llm({}) is None
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        build_llm({"ARP_LLM_PROVIDER": "anthropic"})
    with pytest.raises(LLMError, match="onbekende"):
        build_llm({"ARP_LLM_PROVIDER": "iets-anders"})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-sleutel")
    assert build_llm({"ARP_LLM_PROVIDER": "anthropic"}).model == "claude-haiku-5-5"


def test_quota_defaults_and_overrides():
    assert parse_quota({}) == {"news": 50, "research": 30, "devils_advocate": 30}
    assert parse_quota({"ARP_DAILY_QUOTA": "news=5, research=x, onbekend=9"})["news"] == 5
    assert parse_quota({"ARP_DAILY_QUOTA": "news=5, research=x"})["research"] == 30


def test_model_agents_exist_only_with_a_model(store, snapshot):
    without = build_orchestrator(store, {})
    with pytest.raises(UnknownTaskType):
        without.submit("news.summarize", snapshot, {"items": []})
    with_llm = build_orchestrator(store, {}, llm=FakeLLM(lambda s, p: "{}"))
    assert with_llm.submit("news.summarize", snapshot, {"items": []})[1] is True


def test_daily_quota_stops_model_runs(store, snapshot):
    llm = FakeLLM(lambda s, p: json.dumps({"relevant": True, "summary": "x y", "tickers": [], "claims": []}))
    orch = build_orchestrator(store, {"ARP_DAILY_QUOTA": "news=1"}, llm=llm)
    a, _ = orch.submit("news.summarize", snapshot, {"items": [{"id": "1", "text": "a"}]})
    b, _ = orch.submit("news.summarize", snapshot, {"items": [{"id": "2", "text": "b"}]})
    assert orch.run(a.id).status == "completed" and orch.run(b.id).status == "blocked_quota"


# -- opdrachtregel-handlers ---------------------------------------------------------------------------
def test_cmd_news_prints_digest(store, tmp_path, capsys):
    f = tmp_path / "items.json"
    f.write_text(json.dumps([{"id": "n1", "title": "Nvidia", "text": "Prognose omhoog.", "source": "s"}]))
    llm = FakeLLM(lambda s, p: json.dumps({"relevant": True, "summary": "Nvidia verhoogt de prognose.",
                                           "tickers": [], "sentiment": "positief", "claims": []}))
    assert cmd_news(store, {}, llm, str(f), notify=False) == 0
    out = capsys.readouterr().out
    assert "1 relevant" in out and "[positief] Nvidia verhoogt de prognose." in out


def test_cmd_debate_runs_and_notifies_once(store, tmp_path, capsys, monkeypatch):
    f = tmp_path / "evidence.json"
    f.write_text(json.dumps([{"id": "e1", "text": "capex stijgt", "source": "s"}]))
    seen = []
    monkeypatch.setattr("arp.wiring.build_notifiers", lambda env: [type("N", (), {
        "name": "t", "send": lambda self, s, b, lvl="info": seen.append(s)})()])
    research = json.dumps({"thesis": "Sterk.", "confidence": 0.7, "supporting": ["e1"], "caveats": []})
    devil = json.dumps({"verdict": "houdbaar", "objections": []})

    def model(system, prompt):
        return devil if "Devil" in system else research
    assert cmd_debate(store, {}, FakeLLM(model), "Q?", str(f), notify=True) == 0
    assert "afgerond" in capsys.readouterr().out and len(seen) == 1
    assert cmd_debate(store, {}, FakeLLM(model), "Q?", str(f), notify=True) == 0
    assert len(seen) == 1                                # zelfde debat: geen tweede melding


def test_cli_news_without_model_explains_what_to_set(tmp_path, capsys):
    f = tmp_path / "i.json"
    f.write_text("[]")
    assert main(["--db", f"sqlite:///{tmp_path / 'a.db'}", "news", "--items", str(f)]) == 1
    assert "ARP_LLM_PROVIDER" in capsys.readouterr().err


def test_cli_bench_anthropic_without_key_fails_cleanly(capsys):
    assert main(["bench", "--provider", "anthropic"]) == 1
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
