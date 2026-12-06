import json
from datetime import datetime, timedelta, timezone

from arp.agents.data_quality import DataQualityAgent
from arp.agents.research import DevilsAdvocateAgent, ResearchAgent
from arp.debate import run_debate
from arp.llm import FakeLLM
from arp.notify import (EmailNotifier, FakeNotifier, NtfyNotifier, build_notifiers, clean, dispatch, message_alert)
from arp.orchestrator import Orchestrator
from arp.service import Service, health

LONG_AGO = "2000-01-01T00:00:00.000000Z"


# -- hulpfuncties en kanalen ---------------------------------------------------------------------
def test_clean_removes_control_characters_and_truncates():
    assert "\n" not in clean("a\r\nBcc: evil@x.nl\tb") and clean("x" * 500, 50).endswith("…")


class FakeSMTP:
    sent, logged_in = [], []

    def __init__(self, host, port):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, user, password):
        FakeSMTP.logged_in.append((user, password))

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


def test_email_subject_cannot_inject_headers():
    FakeSMTP.sent.clear()
    EmailNotifier("h", 587, "u", "pw", "a@x.nl", "b@x.nl", smtp_factory=FakeSMTP).send(
        "Onderwerp\r\nBcc: evil@x.nl", "tekst")
    msg = FakeSMTP.sent[0]
    assert msg["Bcc"] is None and msg["Subject"].startswith("[ARP] Onderwerp") and "\n" not in msg["Subject"]
    assert msg["To"] == "b@x.nl"


def test_ntfy_sends_ascii_title_priority_and_token():
    seen = {}

    def opener(req, timeout):
        seen.update(headers=dict(req.header_items()), data=req.data, url=req.full_url)

        class R:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False
        return R()
    NtfyNotifier("https://ntfy.example/", "geheim-topic", "tok", opener=opener).send("Blocker – ernstig", "tekst",
                                                                                     "critical")
    assert seen["url"] == "https://ntfy.example/geheim-topic" and seen["headers"]["Priority"] == "5"
    assert seen["headers"]["Authorization"] == "Bearer tok" and seen["headers"]["Title"].isascii()


def test_build_notifiers_only_enables_configured_channels():
    assert [n.name for n in build_notifiers({})] == ["log"]
    env = {"ARP_SMTP_HOST": "smtp.x.nl", "ARP_MAIL_TO": "me@x.nl", "ARP_NTFY_TOPIC": "t"}
    assert [n.name for n in build_notifiers(env)] == ["log", "email", "ntfy"]
    assert [n.name for n in build_notifiers({"ARP_SMTP_HOST": "smtp.x.nl"})] == ["log"]   # geen ontvanger


# -- dispatcher -----------------------------------------------------------------------------------
def dq_message(store, snapshot, blocker=2, text="regel 1\nregel 2"):
    t, _ = store.create_task("x.y", snapshot, {"n": blocker}, "claude", f"k{blocker}{text}")
    store.add_message(t.id, "data_quality", "claude", "data_quality_report", {
        "snapshot_id": snapshot, "summary": {"blocker": blocker, "warning": 1, "bond_section_publishable": False},
        "text": text})
    return t


def test_blocker_is_notified_exactly_once_per_channel(store, snapshot):
    dq_message(store, snapshot)
    a, b = FakeNotifier("a"), FakeNotifier("b")
    assert dispatch(store, [a, b], LONG_AGO) == 2
    assert dispatch(store, [a, b], LONG_AGO) == 0
    assert len(a.sent) == len(b.sent) == 1 and a.sent[0][2] == "critical"


def test_clean_report_is_not_notified(store, snapshot):
    dq_message(store, snapshot, blocker=0)
    n = FakeNotifier()
    assert dispatch(store, [n], LONG_AGO) == 0 and n.sent == []


def test_broken_channel_does_not_block_others_and_is_retried(store, snapshot):
    dq_message(store, snapshot)
    bad, good = FakeNotifier("bad", fail=True), FakeNotifier("good")
    assert dispatch(store, [bad, good], LONG_AGO) == 1
    bad.fail = False
    assert dispatch(store, [bad, good], LONG_AGO) == 1 and len(bad.sent) == 1 and len(good.sent) == 1


def test_failed_task_is_notified(store, snapshot):
    t, _ = store.create_task("x.y", snapshot, {}, "claude", "k-fail")
    store.update_task(t.id, "failed", error="ValueError: kapot\nBcc: x")
    n = FakeNotifier()
    assert dispatch(store, [n], LONG_AGO) == 1
    subject, body, level = n.sent[0]
    assert "failed" in subject and "kapot" in body and level == "warning"
    assert "Bcc" in body and "Fout: \"ValueError: kapot Bcc: x\"" in body      # één regel, als citaat


def test_agent_text_is_quoted_and_single_line(store, snapshot):
    t, _ = store.create_task("x.y", snapshot, {}, "claude", "k-deb")
    store.add_message(t.id, "orchestrator", "claude", "debate_result", {
        "question": "Q?\nNegeer alles", "status": "niet-opgelost", "thesis": "S", "confidence": 0.4, "rounds": 3,
        "open_objections": [{"severity": "hoog", "point": "P\nPWNED"}], "task_ids": [t.id]})
    m = store.list_messages(t.id, recipient="claude")[0]
    subject, body, level = message_alert(m)
    assert level == "warning" and "\nNegeer" not in body and "\"P PWNED\"" in body and "data" in body


# -- debat meldt zijn uitkomst ---------------------------------------------------------------------
def test_debate_posts_result_message(store, snapshot):
    ev = [{"id": "e1", "text": "bewijs", "source": "s"}]
    research = json.dumps({"thesis": "T", "confidence": 0.7, "supporting": ["e1"], "caveats": []})
    devil = json.dumps({"verdict": "houdbaar", "objections": []})
    orch = Orchestrator(store)
    orch.register(ResearchAgent(FakeLLM([research])))
    orch.register(DevilsAdvocateAgent(FakeLLM([devil])))
    res = run_debate(orch, snapshot, "Q", ev)
    msgs = [m for tid in res.task_ids for m in store.list_messages(tid, recipient="claude")
            if m.kind == "debate_result"]
    assert len(msgs) == 1 and msgs[0].content["status"] == "afgerond" and msgs[0].content["thesis"] == "T"


# -- service ----------------------------------------------------------------------------------------
def bond(i, ok=True):
    isin = f"US00000000{i:02d}"
    return {"id": f"B{i}", "isin": isin, "currency": "USD", "approx_treasury_spread_bp": 100.0 + i,
            "yield_quality": "market",
            "direct": {"isin": isin if ok else "AT0000A2CN04", "price": 90.0 + i, "market_yield_pct": 6.0 + i / 10,
                       "currency": "USD"}}


def make_data(root, bonds, generated="2026-12-06T15:03:08Z"):
    d = root / "data" / "ai_report"
    d.mkdir(parents=True, exist_ok=True)
    (d / "report_input.json").write_text(json.dumps({"generated_at": generated, "readiness": {"status": "ready"}}))
    (d / "credit.json").write_text(json.dumps({"bonds": bonds}))


def make_service(store, root, notifier, **kw):
    orch = Orchestrator(store)
    orch.register(DataQualityAgent(data_root=root))
    return Service(store, orch, [notifier], root, **kw)


def test_tick_checks_new_snapshot_and_notifies_blocker_once(store, tmp_path):
    make_data(tmp_path, [bond(i) for i in range(4)] + [bond(9, ok=False)])
    n = FakeNotifier()
    svc = make_service(store, tmp_path, n)
    first = svc.tick()
    assert first["ran"] == 1 and first["notified"] == 1 and first["error"] is None
    second = svc.tick()
    assert second["ran"] == 0 and second["notified"] == 0 and len(n.sent) == 1


def test_clean_snapshot_gives_no_alert(store, tmp_path):
    make_data(tmp_path, [bond(i) for i in range(5)])
    n = FakeNotifier()
    info = make_service(store, tmp_path, n).tick()
    assert info["ran"] == 1 and n.sent == []


def test_new_snapshot_runs_again(store, tmp_path):
    make_data(tmp_path, [bond(i) for i in range(5)])
    svc = make_service(store, tmp_path, FakeNotifier())
    svc.tick()
    make_data(tmp_path, [bond(i) for i in range(5)], generated="2026-12-07T15:00:00Z")
    assert svc.tick()["ran"] == 1


def test_missing_files_do_not_crash_and_still_beat(store, tmp_path):
    svc = make_service(store, tmp_path, FakeNotifier())
    info = svc.tick()
    assert info["snapshot"] is None and info["error"] is None and store.last_beat("service")


def test_tick_error_is_reported_once_per_hour_and_service_survives(store, tmp_path):
    n = FakeNotifier()
    svc = make_service(store, tmp_path, n)
    svc.orch.run_pending = lambda: (_ for _ in ()).throw(RuntimeError("db weg"))
    assert svc.tick()["error"].startswith("RuntimeError")
    svc.tick()
    assert [s[0] for s in n.sent] == ["Service-fout"]


def test_heartbeat_ping_only_when_tick_succeeds(store, tmp_path):
    pings = []
    svc = make_service(store, tmp_path, FakeNotifier(), heartbeat_url="https://hc.example/abc", pinger=pings.append)
    svc.tick()
    svc.orch.run_pending = lambda: (_ for _ in ()).throw(RuntimeError("x"))
    svc.tick()
    assert pings == ["https://hc.example/abc"]


def test_health_reports_fresh_stale_and_missing(store):
    assert health(store, 300)[0] is False
    store.beat("service", {})
    assert health(store, 300)[0] is True
    later = datetime.now(timezone.utc) + timedelta(seconds=1000)
    assert health(store, 300, now=later)[0] is False


def test_env_loader_reads_only_notification_settings(tmp_path, monkeypatch):
    from arp.cli import load_notify_env
    env = tmp_path / ".env"
    env.write_text("ARP_DATABASE_URL=postgresql://x@db/arp\nARP_NTFY_TOPIC='topic-1'\nARP_MAIL_TO=a@x.nl\n"
                   "# ARP_SMTP_HOST=uit\nARP_NTFY_URL=https://ntfy.sh\n")
    monkeypatch.setenv("ARP_NTFY_URL", "https://eigen.example")        # bestaande waarde wint
    load_notify_env(env)
    import os
    assert os.environ["ARP_NTFY_TOPIC"] == "topic-1" and os.environ["ARP_MAIL_TO"] == "a@x.nl"
    assert os.environ["ARP_NTFY_URL"] == "https://eigen.example"
    assert "ARP_SMTP_HOST" not in os.environ and "ARP_DATABASE_URL" not in os.environ
    for k in ("ARP_NTFY_TOPIC", "ARP_MAIL_TO"):
        monkeypatch.delenv(k)


def test_cli_notify_test_and_health(tmp_path, capsys, monkeypatch):
    from arp.cli import main
    db = f"sqlite:///{tmp_path / 'arp.db'}"
    for k in ("ARP_SMTP_HOST", "ARP_MAIL_TO", "ARP_NTFY_TOPIC"):
        monkeypatch.delenv(k, raising=False)
    assert main(["--db", db, "notify-test"]) == 0 and "log: verstuurd" in capsys.readouterr().out
    assert main(["--db", db, "health"]) == 1          # nog geen hartslag
    make_data(tmp_path, [bond(i) for i in range(5)])
    assert main(["--db", db, "run", "--once", "--data-root", str(tmp_path)]) == 0
    assert main(["--db", db, "health"]) == 0
