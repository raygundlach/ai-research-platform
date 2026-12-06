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


NOTIFY_ENV_PREFIXES = ("ARP_SMTP_", "ARP_MAIL_", "ARP_NTFY_", "ARP_HEARTBEAT_")


def load_notify_env(path: str | Path = ".env") -> None:
    """Leest alleen de meldingsinstellingen uit .env (bij lokaal gebruik). Bestaande omgevingswaarden winnen.
    Bewust een witte lijst: ARP_DATABASE_URL in .env wijst naar de Docker-host en mag lokaal niets overschrijven."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.startswith(NOTIFY_ENV_PREFIXES) and key not in os.environ:
            os.environ[key] = value.strip().strip("\"'")


def main(argv: list[str] | None = None) -> int:
    load_notify_env()
    ap = argparse.ArgumentParser(prog="arp")
    ap.add_argument("--db", default=os.environ.get("ARP_DATABASE_URL", "sqlite:///arp.db"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="database-migraties toepassen")
    dq = sub.add_parser("dq", help="Data Quality Agent op een snapshot van ai-marktdata")
    dq.add_argument("--input", required=True, help="report_input.json")
    dq.add_argument("--credit", required=True, help="credit.json")
    dq.add_argument("--data-root", help="alleen bestanden binnen deze map toestaan")
    dq.add_argument("--fail-on-blocker", action="store_true")
    bn = sub.add_parser("bench", help="modeltest met verzonnen testdata (geen database nodig)")
    bn.add_argument("--base-url", required=True, help="bv. http://localhost:11434/v1 (Ollama)")
    bn.add_argument("--model", required=True)
    bn.add_argument("--api-key-env", help="naam van de omgevingsvariabele met de sleutel (niet de sleutel zelf)")
    bn.add_argument("--repeats", type=int, default=1)
    bn.add_argument("--out", help="schrijf het volledige resultaat als JSON naar dit bestand")
    rn = sub.add_parser("run", help="service: nieuwe snapshots controleren en meldingen sturen")
    rn.add_argument("--data-root", default=os.environ.get("ARP_DATA_ROOT", "/data/marktdata"))
    rn.add_argument("--interval", type=float, default=float(os.environ.get("ARP_INTERVAL_S", "60")))
    rn.add_argument("--once", action="store_true", help="één ronde en stoppen (bv. voor een cron-taak)")
    hl = sub.add_parser("health", help="exitcode 0 als de service recent een hartslag gaf")
    hl.add_argument("--max-age", type=float, default=300.0)
    sub.add_parser("notify-test", help="stuur een testmelding via alle ingestelde kanalen")
    a = ap.parse_args(argv)

    if a.cmd == "notify-test":
        from .notify import build_notifiers
        failed = 0
        for n in build_notifiers(os.environ):
            try:
                n.send("Testmelding", "Dit is een testmelding van het AI Research Platform.", "info")
                print(f"{n.name}: verstuurd")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"{n.name}: mislukt ({type(exc).__name__})", file=sys.stderr)
        return 1 if failed else 0

    if a.cmd == "health":
        from .service import health
        try:
            ok, text = health(open_store(a.db), a.max_age)
        except Exception as exc:  # noqa: BLE001
            ok, text = False, f"database niet bereikbaar ({type(exc).__name__})"
        print(text)
        return 0 if ok else 1

    if a.cmd == "bench":
        from .bench import dumps, format_report, run_bench
        from .llm import LLMError
        from .llm_openai import OpenAICompatClient
        try:
            llm = OpenAICompatClient(a.base_url, a.model, a.api_key_env)
        except LLMError as exc:
            print(exc, file=sys.stderr)
            return 1
        rep = run_bench(llm, a.repeats)
        print(format_report(a.model, rep))
        if a.out:
            Path(a.out).write_text(dumps(rep), encoding="utf-8")
        return 0

    store = open_store(a.db)
    applied = store.migrate()
    if applied:
        print("migraties toegepast:", ", ".join(applied))
    if a.cmd == "migrate":
        return 0

    if a.cmd == "run":
        import logging
        from .notify import build_notifiers
        from .service import Service
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        orch = Orchestrator(store)
        orch.register(DataQualityAgent(data_root=a.data_root))
        svc = Service(store, orch, build_notifiers(os.environ), a.data_root,
                      heartbeat_url=os.environ.get("ARP_HEARTBEAT_URL"))
        if a.once:
            info = svc.tick()
            print(info)
            return 1 if info["error"] else 0
        svc.run_forever(a.interval)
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
