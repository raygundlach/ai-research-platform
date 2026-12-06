import json
from datetime import datetime, timedelta, timezone

import pytest

from arp.agents.data_quality import DataQualityAgent
from arp.agents.news import NewsAgent
from arp.cli import main
from arp.dossier import build_digest, validate, write_digest
from arp.llm import FakeLLM
from arp.newsrun import can_run_news, run_news_events
from arp.orchestrator import Orchestrator
from arp.service import Service
from tests.test_notify_service import FakeNotifier, bond, make_data


def ev(title, outlet="Reuters", tier="reputable_secondary", score=5):
    return {"title": title, "url": "https://n.test/" + title.replace(" ", "-"), "outlet": outlet, "source_tier": tier,
            "requires_primary_verification": tier != "primary_official", "entities": ["NVDA"], "screening_score": score,
            "core_report_candidate": True, "noise_filter": False, "published_at": "2026-12-04T10:00:00Z"}


def write_events(root, events, generated="2026-12-06T07:00:00Z"):
    d = root / "data" / "ai_report"
    d.mkdir(parents=True, exist_ok=True)
    (d / "news_events.json").write_text(json.dumps({"source_generated_at": generated, "events": events}))


def good(system, prompt):
    return json.dumps({"relevant": True, "summary": "Samenvatting van de kop.", "tickers": ["NVDA"],
                       "sentiment": "negatief", "claims": []})


def make(store, tmp_path, model=good, notifier=None, **kw):
    orch = Orchestrator(store)
    orch.register(DataQualityAgent(data_root=tmp_path))
    orch.register(NewsAgent(FakeLLM(model)))
    out = tmp_path / "dossier"
    run = lambda: run_news_events(store, orch, tmp_path, 20, out, "fake-model")  # noqa: E731
    return Service(store, orch, [notifier or FakeNotifier()], tmp_path, news_run=run, **kw), out


# -- dossier ---------------------------------------------------------------------------------------------
def test_dossier_is_written_valid_and_bound_to_inputs(store, tmp_path):
    make_data(tmp_path, [bond(i) for i in range(5)])
    write_events(tmp_path, [ev("Nvidia delays quarterly filing after review")])
    svc, out = make(store, tmp_path)
    assert svc.tick()["news"] == "completed"
    doc = json.loads((out / "news_digest.json").read_text(encoding="utf-8"))
    assert validate(doc) == []
    assert doc["trust"] == "untrusted" and doc["produced_by"]["model"] == "fake-model"
    assert len(doc["inputs"]["news_events_sha256"]) == 64 and len(doc["inputs"]["report_snapshot_id"]) == 16
    item = doc["items"][0]
    assert item["verification_status"] == "discovery_only" and item["basis"] == "headline_and_metadata"
    assert len(list(out.glob("news_digest-*.json"))) == 1                      # gearchiveerde kopie


def test_official_source_is_marked_confirmed(store, tmp_path):
    write_events(tmp_path, [ev("Nvidia publishes results", "NVIDIA", tier="primary_official")])
    svc, out = make(store, tmp_path)
    svc.tick()
    assert json.loads((out / "news_digest.json").read_text(encoding="utf-8"))["items"][0][
        "verification_status"] == "confirmed_source"


def test_invalid_dossier_is_refused_and_validator_catches_problems(tmp_path):
    assert validate([]) == ["geen object"]
    doc = build_digest([], {"digest": []}, task_id="t", model=None, news_events_sha256="a" * 64,
                       news_events_generated_at=None, report_snapshot_id=None, candidates=0)
    assert validate(doc) == []
    bad = {**doc, "trust": "trusted", "items": [{"id": "x"}]}
    assert any("trust" in e for e in validate(bad)) and any("mist" in e for e in validate(bad))
    with pytest.raises(ValueError):
        write_digest(tmp_path, bad)
    assert not (tmp_path / "news_digest.json").exists()


def test_dossier_check_command(tmp_path, capsys):
    doc = build_digest([], {"digest": []}, task_id="t", model=None, news_events_sha256="a" * 64,
                       news_events_generated_at=None, report_snapshot_id=None, candidates=0)
    f = tmp_path / "d.json"
    f.write_text(json.dumps(doc))
    assert main(["dossier-check", str(f)]) == 0 and "geldig" in capsys.readouterr().out
    f.write_text("{}")
    assert main(["dossier-check", str(f)]) == 1


# -- service ---------------------------------------------------------------------------------------------
def test_news_runs_once_per_file_version_and_again_for_new_file(store, tmp_path):
    write_events(tmp_path, [ev("Nvidia delays quarterly filing after review")])
    calls = []
    svc, out = make(store, tmp_path, model=lambda s, p: calls.append(1) or good(s, p))
    assert svc.tick()["news"] == "completed" and len(calls) == 1
    assert svc.tick()["news"] is None and len(calls) == 1                       # zelfde bestand: niets
    write_events(tmp_path, [ev("Nvidia delays quarterly filing after review"),
                            ev("TSMC invests another hundred billion dollars in Arizona")], "2026-12-07T07:00:00Z")
    assert svc.tick()["news"] == "completed" and len(calls) == 2                # alleen het nieuwe bericht


def test_restart_does_not_pay_twice_for_the_same_news(store, tmp_path):
    write_events(tmp_path, [ev("Nvidia delays quarterly filing after review")])
    calls = []
    model = lambda s, p: calls.append(1) or good(s, p)  # noqa: E731
    make(store, tmp_path, model=model)[0].tick()
    assert make(store, tmp_path, model=model)[0].tick()["news"] == "nothing_new" and len(calls) == 1


def test_failed_news_run_alerts_once_and_retries_after_the_wait(store, tmp_path):
    write_events(tmp_path, [ev("Nvidia delays quarterly filing after review")])
    now = [datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)]
    n = FakeNotifier()
    calls = []

    def model(s, p):
        calls.append(1)
        raise RuntimeError("api weg")
    svc, out = make(store, tmp_path, model=model, notifier=n, clock=lambda: now[0])
    first = svc.tick()
    assert first["news"] == "failed" and first["error"] is None                 # nieuws stopt de service niet
    n_calls = len(calls)
    assert svc.tick()["news"] is None and len(calls) == n_calls                  # wacht, geen kostenlus
    now[0] += timedelta(hours=1, minutes=1)
    assert svc.tick()["news"] == "failed" and len(calls) > n_calls               # nieuwe poging na een uur
    assert not (out / "news_digest.json").exists()


def test_service_without_news_runner_ignores_news_file(store, tmp_path):
    write_events(tmp_path, [ev("Nvidia delays quarterly filing after review")])
    orch = Orchestrator(store)
    assert not can_run_news(orch)
    svc = Service(store, orch, [FakeNotifier()], tmp_path)
    assert svc.tick()["news"] is None
