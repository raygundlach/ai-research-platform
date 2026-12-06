from arp.models import Finding


def test_migrate_is_idempotent(store):
    assert store.migrate() == []          # de fixture heeft al gemigreerd


def test_snapshot_roundtrip(store, snapshot):
    s = store.get_snapshot(snapshot)
    assert s["source"] == "test" and s["meta"] == {"k": "v"}
    assert s["generated_at"].startswith("2026-12-04T21:42:19")
    assert store.get_snapshot("bestaat-niet") is None


def test_create_task_is_idempotent(store, snapshot):
    t1, created1 = store.create_task("x.y", snapshot, {"a": 1}, "claude", "key-1")
    t2, created2 = store.create_task("x.y", snapshot, {"a": 1}, "claude", "key-1")
    assert created1 and not created2 and t1.id == t2.id
    assert t1.status == "pending" and t1.payload == {"a": 1}


def test_task_requires_known_snapshot(store):
    import pytest
    with pytest.raises(Exception):
        store.create_task("x.y", "onbekend", {}, "claude", "key-2")


def test_update_task_and_result(store, snapshot):
    t, _ = store.create_task("x.y", snapshot, {}, "claude", "key-3")
    store.update_task(t.id, "completed", result={"ok": True})
    got = store.get_task(t.id)
    assert got.status == "completed" and got.result == {"ok": True} and got.is_final


def test_messages_are_ordered_filtered_and_untrusted(store, snapshot):
    t, _ = store.create_task("x.y", snapshot, {}, "claude", "key-4")
    store.add_message(t.id, "news", "research", "finding", {"n": 1}, round=0)
    store.add_message(t.id, "research", "devil", "claim", {"n": 2}, round=1)
    store.add_message(t.id, "devil", "research", "counter", {"n": 3}, round=2)
    assert [m.content["n"] for m in store.list_messages(t.id)] == [1, 2, 3]
    assert [m.content["n"] for m in store.list_messages(t.id, recipient="research")] == [1, 3]
    first = store.list_messages(t.id)[0]
    assert first.trust == "untrusted"
    assert [m.content["n"] for m in store.list_messages(t.id, after_id=first.id)] == [2, 3]
    assert store.max_round(t.id) == 2


def test_runs_are_counted_per_agent(store, snapshot):
    t, _ = store.create_task("x.y", snapshot, {}, "claude", "key-5")
    r = store.start_run(t.id, "news")
    store.finish_run(r, "completed")
    store.start_run(t.id, "news")
    store.start_run(t.id, "research")
    assert store.count_runs_since("news", "2000-01-01T00:00:00.000000Z") == 2
    assert store.count_runs_since("news", "2999-01-01T00:00:00.000000Z") == 0


def test_findings_roundtrip(store, snapshot):
    t, _ = store.create_task("x.y", snapshot, {}, "claude", "key-6")
    n = store.save_findings(t.id, snapshot, [
        Finding("R1", "blocker", "obligaties", "B1", "stuk", {"x": 1}, "herstel"),
        Finding("R2", "warning", "obligaties", None, "let op")])
    assert n == 2
    assert [f.rule for f in store.list_findings(snapshot)] == ["R1", "R2"]
    only = store.list_findings(snapshot, severity="blocker")
    assert len(only) == 1 and only[0].evidence == {"x": 1}
