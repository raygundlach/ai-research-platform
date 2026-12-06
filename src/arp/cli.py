"""Opdrachtregel: arp migrate | arp dq --input ... --credit ... [--fail-on-blocker]"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .agents.data_quality import TASK_TYPE, DataQualityAgent, file_sha256, snapshot_id_for
from .orchestrator import Orchestrator
from .store import open_store


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="arp")
    ap.add_argument("--db", default=os.environ.get("ARP_DATABASE_URL", "sqlite:///arp.db"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="database-migraties toepassen")
    dq = sub.add_parser("dq", help="Data Quality Agent op een snapshot van ai-marktdata")
    dq.add_argument("--input", required=True, help="report_input.json")
    dq.add_argument("--credit", required=True, help="credit.json")
    dq.add_argument("--data-root", help="alleen bestanden binnen deze map toestaan")
    dq.add_argument("--fail-on-blocker", action="store_true")
    a = ap.parse_args(argv)

    store = open_store(a.db)
    applied = store.migrate()
    if applied:
        print("migraties toegepast:", ", ".join(applied))
    if a.cmd == "migrate":
        return 0

    inp = Path(a.input)
    sid = snapshot_id_for(inp)
    generated = json.loads(inp.read_text(encoding="utf-8")).get("generated_at")
    store.upsert_snapshot(sid, "ai-marktdata/report_input.json", generated, file_sha256(inp),
                          {"credit_sha256": file_sha256(a.credit)})
    orch = Orchestrator(store)
    orch.register(DataQualityAgent(data_root=a.data_root))
    task, _ = orch.submit(TASK_TYPE, sid, {"input_path": str(inp.resolve()), "credit_path": str(Path(a.credit).resolve())})
    task = orch.run(task.id)
    if task.status != "completed":
        print(f"taak {task.status}: {task.error}", file=sys.stderr)
        return 1
    print(task.result["text"])
    return 2 if (a.fail_on_blocker and task.result["summary"]["blocker"]) else 0


if __name__ == "__main__":
    sys.exit(main())
