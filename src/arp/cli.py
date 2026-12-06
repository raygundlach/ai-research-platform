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


NOTIFY_ENV_PREFIXES = ("ARP_SMTP_", "ARP_MAIL_", "ARP_NTFY_", "ARP_HEARTBEAT_", "ARP_LLM_", "ARP_DAILY_QUOTA", "ARP_OUTPUT_DIR",
                       "ANTHROPIC_")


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
    bn.add_argument("--provider", choices=["openai", "anthropic"], default="openai",
                    help="anthropic = betaalde Anthropic API (kost geld; 7 cases kosten een fractie van een cent)")
    bn.add_argument("--base-url", help="alleen voor openai-compatibel, bv. http://localhost:11434/v1")
    bn.add_argument("--model", help="verplicht voor openai-compatibel; standaard claude-haiku-5-5 voor anthropic")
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
    nw = sub.add_parser("news", help="News Agent op een JSON-bestand met berichten (gebruikt het ingestelde model)")
    nw.add_argument("--items", required=True, help='JSON-lijst met {"id","title","source","url","text"}')
    nw.add_argument("--notify", action="store_true", help="stuur daarna de bijbehorende meldingen")
    fn = sub.add_parser("fetch-news", help="nieuws ophalen uit vaste RSS-bronnen en door de News Agent laten verwerken")
    fn.add_argument("--feeds", default="feeds.json", help='JSON-lijst met {"name","url"} (alleen https)')
    fn.add_argument("--max-age-hours", type=int, default=48)
    fn.add_argument("--notify", action="store_true")
    ne = sub.add_parser("news-events", help="News Agent op de dagelijkse kandidaten uit het marktrapport (news_events.json)")
    ne.add_argument("--data-root", default=os.environ.get("ARP_DATA_ROOT"), help="alleen-lezen kopie van ai-marktdata")
    ne.add_argument("--top", type=int, default=20, help="maximum aantal nieuwe kandidaten (hoogste score eerst)")
    ne.add_argument("--notify", action="store_true")
    rv = sub.add_parser("review-narrative", help="lezer-controle op narrative-bestanden van het rapport (alleen melden, gebruikt het model)")
    rv.add_argument("files", nargs="+", help="reports/narratives/JJJJ-MM-DD.json")
    rv.add_argument("--out", help="schrijf alle bevindingen als JSON naar dit bestand")
    dc = sub.add_parser("dossier-check", help="controleer of een news_digest.json aan het contract voldoet")
    dc.add_argument("path")
    db = sub.add_parser("debate", help="debat Research Agent / Devil's Advocate (gebruikt het ingestelde model)")
    db.add_argument("--question", required=True)
    db.add_argument("--evidence", required=True, help='JSON-lijst met {"id","text","source"}')
    db.add_argument("--notify", action="store_true", help="stuur daarna de bijbehorende meldingen")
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

    if a.cmd == "review-narrative":
        from dataclasses import asdict
        from .llm import LLMError
        from .llm_anthropic import build_llm
        from .review import format_review, load_narrative, review_narrative
        try:
            llm = build_llm(os.environ)
        except LLMError as exc:
            print(f"model niet beschikbaar: {exc}", file=sys.stderr)
            return 1
        if llm is None:
            print("geen model ingesteld: zet ARP_LLM_PROVIDER=anthropic (en ANTHROPIC_API_KEY) in .env", file=sys.stderr)
            return 1
        report = {}
        for f in a.files:
            res = review_narrative(llm, load_narrative(f))
            print(format_review(Path(f).stem, res))
            report[Path(f).stem] = asdict(res)
        if a.out:
            Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        if hasattr(llm, "total_cost_usd"):
            print(f"\nGeschatte kosten: ${llm.total_cost_usd():.4f}")
        return 0

    if a.cmd == "dossier-check":
        from .dossier import validate
        try:
            errs = validate(json.loads(Path(a.path).read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            errs = [f"onleesbaar: {exc}"]
        print("geldig" if not errs else "ongeldig:\n- " + "\n- ".join(errs))
        return 0 if not errs else 1

    if a.cmd == "bench":
        from .bench import dumps, format_report, run_bench
        from .llm import LLMError
        try:
            if a.provider == "anthropic":
                from .llm_anthropic import DEFAULT_MODEL, AnthropicLLM
                a.model = a.model or DEFAULT_MODEL
                llm = AnthropicLLM(a.model)
            else:
                from .llm_openai import OpenAICompatClient
                if not (a.base_url and a.model):
                    print("--base-url en --model zijn verplicht voor openai-compatibel", file=sys.stderr)
                    return 1
                llm = OpenAICompatClient(a.base_url, a.model, a.api_key_env)
        except LLMError as exc:
            print(exc, file=sys.stderr)
            return 1
        rep = run_bench(llm, a.repeats)
        print(format_report(a.model, rep))
        if hasattr(llm, "total_cost_usd") and llm.total_cost_usd() is not None:
            print(f"\nGeschatte kosten van deze run: ${llm.total_cost_usd():.5f} "
                  f"({llm.total_usage['input_tokens']} in, {llm.total_usage['output_tokens']} uit tokens)")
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
        from .llm import LLMError
        from .llm_anthropic import build_llm
        from .wiring import build_orchestrator
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        try:
            llm = build_llm(os.environ)
        except LLMError as exc:
            print(f"model niet beschikbaar: {exc}", file=sys.stderr)
            return 1
        logging.getLogger("arp").info("modelagents %s", "aan" if llm else "uit (geen ARP_LLM_PROVIDER)")
        orch = build_orchestrator(store, os.environ, a.data_root, llm)
        from .newsrun import can_run_news, run_news_events
        news_run = None
        if llm is not None and can_run_news(orch):
            out_dir = os.environ.get("ARP_OUTPUT_DIR", "dossier")
            news_run = lambda: run_news_events(store, orch, a.data_root, 20, out_dir, getattr(llm, "model", None))  # noqa: E731
            logging.getLogger("arp").info("nieuwsrun aan (dossier in %s)", out_dir)
        svc = Service(store, orch, build_notifiers(os.environ), a.data_root,
                      heartbeat_url=os.environ.get("ARP_HEARTBEAT_URL"), news_run=news_run)
        if a.once:
            info = svc.tick()
            print(info)
            return 1 if info["error"] else 0
        svc.run_forever(a.interval)
        return 0

    if a.cmd in ("news", "debate", "fetch-news", "news-events"):
        from .llm import LLMError
        from .llm_anthropic import build_llm
        from .wiring import cmd_debate, cmd_fetch_news, cmd_news, cmd_news_events
        try:
            llm = build_llm(os.environ)
        except LLMError as exc:
            print(f"model niet beschikbaar: {exc}", file=sys.stderr)
            return 1
        if llm is None:
            print("geen model ingesteld: zet ARP_LLM_PROVIDER=anthropic (en ANTHROPIC_API_KEY) in .env", file=sys.stderr)
            return 1
        if a.cmd == "news-events":
            if not a.data_root:
                print("geef --data-root (of zet ARP_DATA_ROOT) naar de kopie van ai-marktdata", file=sys.stderr)
                return 1
            return cmd_news_events(store, os.environ, llm, a.data_root, a.top, a.notify)
        if a.cmd == "fetch-news":
            return cmd_fetch_news(store, os.environ, llm, a.feeds, a.notify, a.max_age_hours)
        if a.cmd == "news":
            return cmd_news(store, os.environ, llm, a.items, a.notify)
        return cmd_debate(store, os.environ, llm, a.question, a.evidence, a.notify)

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
