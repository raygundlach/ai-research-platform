import json
from pathlib import Path

import pytest

from arp.agents.data_quality import TASK_TYPE, DataQualityAgent, snapshot_id_for
from arp.orchestrator import Orchestrator

FIXTURES = Path(__file__).parent / "fixtures"


def make_bond(i, isin_ok=True, **direct):
    isin = f"US00000000{i:02d}"
    d = {"isin": isin if isin_ok else "AT0000A2CN04", "price": 90.0 + i, "market_yield_pct": 6.0 + i / 10,
         "currency": "USD", **direct}
    return {"id": f"B{i}", "isin": isin, "currency": "USD", "direct": d,
            "approx_treasury_spread_bp": 100.0 + i, "yield_quality": "market"}


def write_snapshot(tmp_path, credit, readiness="ready"):
    inp = tmp_path / "report_input.json"
    inp.write_text(json.dumps({"generated_at": "2026-12-06T15:03:08Z", "readiness": {"status": readiness}}))
    cred = tmp_path / "credit.json"
    cred.write_text(json.dumps(credit))
    return inp, cred


def run_dq(store, inp, cred, data_root=None):
    sid = snapshot_id_for(inp)
    store.upsert_snapshot(sid, "test", "2026-12-06T15:03:08Z", sid)
    orch = Orchestrator(store)
    orch.register(DataQualityAgent(data_root=data_root))
    task, _ = orch.submit(TASK_TYPE, sid, {"input_path": str(inp), "credit_path": str(cred)})
    return orch.run(task.id), sid


def test_clean_snapshot_is_publishable(store, tmp_path):
    inp, cred = write_snapshot(tmp_path, {"bonds": [make_bond(i) for i in range(5)]})
    task, sid = run_dq(store, inp, cred)
    assert task.status == "completed"
    s = task.result["summary"]
    assert s["blocker"] == 0 and s["verified_bonds"] == 5 and s["bond_section_publishable"] is True
    assert store.list_findings(sid) == []


def test_wrong_source_row_is_a_blocker(store, tmp_path):
    bonds = [make_bond(i) for i in range(4)] + [make_bond(4, isin_ok=False)]
    inp, cred = write_snapshot(tmp_path, {"bonds": bonds})
    task, sid = run_dq(store, inp, cred)
    s = task.result["summary"]
    assert s["blocker"] == 1 and s["verified_bonds"] == 4
    f = store.list_findings(sid, severity="blocker")[0]
    assert f.rule == "BOND-ISIN-MISMATCH" and f.item == "B4"


def test_accepted_isin_is_not_a_mismatch(store, tmp_path):
    bond = make_bond(1, isin_ok=False)
    bond["accepted_isins"] = ["AT0000A2CN04"]
    inp, cred = write_snapshot(tmp_path, {"bonds": [bond]})
    task, _ = run_dq(store, inp, cred)
    assert task.result["summary"]["blocker"] == 0


def test_regression_30_november_wrong_source_linking(store, tmp_path):
    """Echte fout van 30-11: alle obligaties kregen dezelfde Oberbank-rij (-0,03 %)."""
    inp = tmp_path / "report_input.json"
    inp.write_text(json.dumps({"generated_at": "2026-11-30T21:27:00Z", "readiness": {"status": "ready"}}))
    cred = FIXTURES / "credit_2026-11-30_bronkoppeling.json"
    task, _ = run_dq(store, inp, cred)
    s = task.result["summary"]
    assert s["blocker"] >= 20
    # één obligatie kwam die dag wel correct binnen (TMX); te weinig om de sectie te publiceren
    assert s["verified_bonds"] <= 1 and s["bond_section_publishable"] is False


def test_not_ready_snapshot_blocks(store, tmp_path):
    inp, cred = write_snapshot(tmp_path, {"bonds": [make_bond(i) for i in range(5)]}, readiness="blocked")
    task, sid = run_dq(store, inp, cred)
    assert any(f.rule == "READINESS" for f in store.list_findings(sid, severity="blocker"))


def test_changed_file_fails_snapshot_binding(store, tmp_path):
    inp, cred = write_snapshot(tmp_path, {"bonds": [make_bond(1)]})
    sid = snapshot_id_for(inp)
    store.upsert_snapshot(sid, "test")
    inp.write_text(json.dumps({"generated_at": "2026-12-06T16:00:00Z", "readiness": {"status": "ready"}}))
    orch = Orchestrator(store)
    orch.register(DataQualityAgent())
    task, _ = orch.submit(TASK_TYPE, sid, {"input_path": str(inp), "credit_path": str(cred)})
    done = orch.run(task.id)
    assert done.status == "failed" and "SnapshotMismatch" in done.error


def test_paths_outside_data_root_are_refused(store, tmp_path):
    inp, cred = write_snapshot(tmp_path, {"bonds": []})
    other = tmp_path / "data"
    other.mkdir()
    task, _ = run_dq(store, inp, cred, data_root=other)
    assert task.status == "failed" and "PermissionError" in task.error


def test_agent_reports_to_claude_only_via_message(store, tmp_path):
    inp, cred = write_snapshot(tmp_path, {"bonds": [make_bond(i) for i in range(3)]})
    task, _ = run_dq(store, inp, cred)
    msgs = store.list_messages(task.id, recipient="claude")
    assert len(msgs) == 1 and msgs[0].kind == "data_quality_report" and msgs[0].sender == "data_quality"


def test_cli_end_to_end(tmp_path, capsys):
    from arp.cli import main
    inp, cred = write_snapshot(tmp_path, {"bonds": [make_bond(i) for i in range(4)] + [make_bond(9, isin_ok=False)]})
    code = main(["--db", f"sqlite:///{tmp_path / 'arp.db'}", "dq", "--input", str(inp), "--credit", str(cred),
                 "--fail-on-blocker"])
    out = capsys.readouterr().out
    assert code == 2 and "BLOCKER" in out and "BOND-ISIN-MISMATCH" in out
