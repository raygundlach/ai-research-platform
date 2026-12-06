"""Opslag: dezelfde SQL voor PostgreSQL (productie) en SQLite (lokale tests).

Verschillen tussen de twee zitten alleen in placeholders, JSON- en tijdstempelkolommen.
Alle methoden committen direct; een slot maakt één verbinding veilig voor meerdere threads
(de orchestrator draait agents in een worker-thread).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from importlib import resources
from typing import Any, Iterable

from .models import UNTRUSTED, Finding, Message, Task, now_iso


def _iso(value: Any) -> Any:
    """Tijdstip uit de database altijd als ISO-tekst teruggeven (PostgreSQL levert datetime)."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return value


def _obj(value: Any) -> Any:
    """JSON uit de database: PostgreSQL levert al een object, SQLite tekst."""
    if isinstance(value, (str, bytes)):
        return json.loads(value)
    return value


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Store:
    dialect = ""
    _json = "?"   # placeholder voor een JSON-waarde
    _ts = "?"     # placeholder voor een tijdstempel

    def __init__(self) -> None:
        self._lock = threading.RLock()

    # -- te implementeren door de dialecten -----------------------------------------------
    def _execute(self, sql: str, params: Iterable[Any] = ()) -> tuple[list[tuple], int]:
        raise NotImplementedError

    def _run_script(self, sql: str) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    # -- migraties ----------------------------------------------------------------------
    def migrate(self) -> list[str]:
        """Past ontbrekende migraties toe, in volgorde. Geeft de nieuw toegepaste versies terug."""
        with self._lock:
            self._execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                          "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            done = {r[0] for r in self._execute("SELECT version FROM schema_migrations")[0]}
            folder = resources.files("arp") / "migrations" / self.dialect
            files = sorted((f for f in folder.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
            applied = []
            for f in files:
                version = f.name[:-4]
                if version in done:
                    continue
                self._run_script(f.read_text(encoding="utf-8"))
                self._execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                              (version, now_iso()))
                applied.append(version)
            return applied

    # -- snapshots ----------------------------------------------------------------------
    def upsert_snapshot(self, snapshot_id: str, source: str, generated_at: str | None = None,
                        sha256: str | None = None, meta: dict | None = None) -> None:
        self._execute(
            f"INSERT INTO snapshots (id, source, generated_at, sha256, meta, created_at) "
            f"VALUES (?, ?, {self._ts}, ?, {self._json}, {self._ts}) ON CONFLICT (id) DO NOTHING",
            (snapshot_id, source, generated_at, sha256, _dump(meta or {}), now_iso()))

    def get_snapshot(self, snapshot_id: str) -> dict | None:
        rows, _ = self._execute("SELECT id, source, generated_at, sha256, meta FROM snapshots WHERE id = ?",
                                (snapshot_id,))
        if not rows:
            return None
        r = rows[0]
        return {"id": r[0], "source": r[1], "generated_at": _iso(r[2]), "sha256": r[3], "meta": _obj(r[4])}

    # -- taken ----------------------------------------------------------------------------
    _TASK_COLS = ("id, type, snapshot_id, requested_by, status, payload, idempotency_key, "
                  "created_at, updated_at, result, error, deadline_at")

    def _task(self, r: tuple) -> Task:
        return Task(id=r[0], type=r[1], snapshot_id=r[2], requested_by=r[3], status=r[4],
                    payload=_obj(r[5]), idempotency_key=r[6], created_at=_iso(r[7]), updated_at=_iso(r[8]),
                    result=_obj(r[9]) if r[9] is not None else None, error=r[10], deadline_at=_iso(r[11]))

    def create_task(self, task_type: str, snapshot_id: str, payload: dict, requested_by: str,
                    idempotency_key: str, deadline_at: str | None = None) -> tuple[Task, bool]:
        """Maakt een taak. Bestaat de idempotency_key al, dan komt de bestaande taak terug (created=False)."""
        with self._lock:
            now = now_iso()
            _, n = self._execute(
                f"INSERT INTO tasks (id, type, snapshot_id, requested_by, status, payload, idempotency_key, "
                f"deadline_at, created_at, updated_at) "
                f"VALUES (?, ?, ?, ?, 'pending', {self._json}, ?, {self._ts}, {self._ts}, {self._ts}) "
                f"ON CONFLICT (idempotency_key) DO NOTHING",
                (uuid.uuid4().hex, task_type, snapshot_id, requested_by, _dump(payload),
                 idempotency_key, deadline_at, now, now))
            rows, _ = self._execute(f"SELECT {self._TASK_COLS} FROM tasks WHERE idempotency_key = ?",
                                    (idempotency_key,))
            return self._task(rows[0]), n == 1

    def get_task(self, task_id: str) -> Task | None:
        rows, _ = self._execute(f"SELECT {self._TASK_COLS} FROM tasks WHERE id = ?", (task_id,))
        return self._task(rows[0]) if rows else None

    def pending_task_ids(self) -> list[str]:
        rows, _ = self._execute("SELECT id FROM tasks WHERE status = 'pending' ORDER BY created_at, id")
        return [r[0] for r in rows]

    def update_task(self, task_id: str, status: str, result: dict | None = None,
                    error: str | None = None) -> None:
        self._execute(
            f"UPDATE tasks SET status = ?, result = {self._json}, error = ?, updated_at = {self._ts} WHERE id = ?",
            (status, _dump(result) if result is not None else None, error, now_iso(), task_id))

    # -- agent-runs en quota ------------------------------------------------------------
    def start_run(self, task_id: str, agent: str) -> int:
        rows, _ = self._execute(
            f"INSERT INTO agent_runs (task_id, agent, status, started_at) VALUES (?, ?, 'running', {self._ts}) "
            f"RETURNING id", (task_id, agent, now_iso()))
        return rows[0][0]

    def finish_run(self, run_id: int, status: str, error: str | None = None) -> None:
        self._execute(f"UPDATE agent_runs SET status = ?, finished_at = {self._ts}, error = ? WHERE id = ?",
                      (status, now_iso(), error, run_id))

    def count_runs_since(self, agent: str, since_iso: str) -> int:
        rows, _ = self._execute(f"SELECT COUNT(*) FROM agent_runs WHERE agent = ? AND started_at >= {self._ts}",
                                (agent, since_iso))
        return int(rows[0][0])

    # -- berichten ----------------------------------------------------------------------
    def add_message(self, task_id: str, sender: str, recipient: str, kind: str, content: dict,
                    round: int = 0, trust: str = UNTRUSTED) -> int:
        rows, _ = self._execute(
            f"INSERT INTO agent_messages (task_id, sender, recipient, kind, round, trust, content, created_at) "
            f"VALUES (?, ?, ?, ?, ?, ?, {self._json}, {self._ts}) RETURNING id",
            (task_id, sender, recipient, kind, round, trust, _dump(content), now_iso()))
        return rows[0][0]

    def list_messages(self, task_id: str, recipient: str | None = None, after_id: int = 0) -> list[Message]:
        sql = ("SELECT id, task_id, sender, recipient, kind, round, trust, content, created_at "
               "FROM agent_messages WHERE task_id = ? AND id > ?")
        params: list[Any] = [task_id, after_id]
        if recipient is not None:
            sql += " AND recipient = ?"
            params.append(recipient)
        rows, _ = self._execute(sql + " ORDER BY id", params)
        return [Message(id=r[0], task_id=r[1], sender=r[2], recipient=r[3], kind=r[4], round=r[5],
                        trust=r[6], content=_obj(r[7]), created_at=_iso(r[8])) for r in rows]

    def max_round(self, task_id: str) -> int:
        rows, _ = self._execute("SELECT COALESCE(MAX(round), 0) FROM agent_messages WHERE task_id = ?", (task_id,))
        return int(rows[0][0])

    # -- meldingen en heartbeats -----------------------------------------------------------
    def problem_tasks(self, since_iso: str) -> list[Task]:
        """Taken die zijn mislukt, time-out gingen of door het quotum zijn geblokkeerd, sinds `since_iso`."""
        rows, _ = self._execute(
            f"SELECT {self._TASK_COLS} FROM tasks WHERE status IN ('failed', 'timeout', 'blocked_quota') "
            f"AND updated_at >= {self._ts} ORDER BY updated_at, id", (since_iso,))
        return [self._task(r) for r in rows]

    def messages_to(self, recipient: str, kinds: list[str], since_iso: str) -> list[Message]:
        marks = ", ".join("?" for _ in kinds)
        rows, _ = self._execute(
            f"SELECT id, task_id, sender, recipient, kind, round, trust, content, created_at FROM agent_messages "
            f"WHERE recipient = ? AND kind IN ({marks}) AND created_at >= {self._ts} ORDER BY id",
            [recipient, *kinds, since_iso])
        return [Message(id=r[0], task_id=r[1], sender=r[2], recipient=r[3], kind=r[4], round=r[5],
                        trust=r[6], content=_obj(r[7]), created_at=_iso(r[8])) for r in rows]

    def was_notified(self, key: str, channel: str) -> bool:
        rows, _ = self._execute("SELECT 1 FROM notifications WHERE key = ? AND channel = ?", (key, channel))
        return bool(rows)

    def record_notification(self, key: str, channel: str) -> None:
        self._execute(f"INSERT INTO notifications (key, channel, status, sent_at) VALUES (?, ?, 'sent', {self._ts}) "
                      f"ON CONFLICT (key, channel) DO NOTHING", (key, channel, now_iso()))

    def unseen_ids(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        marks = ", ".join("?" for _ in ids)
        rows, _ = self._execute(f"SELECT id FROM seen_items WHERE id IN ({marks})", tuple(ids))
        return set(ids) - {r[0] for r in rows}

    def mark_seen(self, items: list[tuple[str, str]]) -> None:
        for item_id, source in items:
            self._execute(f"INSERT INTO seen_items (id, source, first_seen) VALUES (?, ?, {self._ts}) "
                          f"ON CONFLICT (id) DO NOTHING", (item_id, source, now_iso()))

    def beat(self, name: str, info: dict | None = None) -> None:
        self._execute(
            f"INSERT INTO heartbeats (name, beat_at, info) VALUES (?, {self._ts}, {self._json}) "
            f"ON CONFLICT (name) DO UPDATE SET beat_at = excluded.beat_at, info = excluded.info",
            (name, now_iso(), _dump(info or {})))

    def last_beat(self, name: str) -> str | None:
        rows, _ = self._execute("SELECT beat_at FROM heartbeats WHERE name = ?", (name,))
        return _iso(rows[0][0]) if rows else None

    # -- datakwaliteit ----------------------------------------------------------------
    def save_findings(self, task_id: str, snapshot_id: str, findings: Iterable[Finding]) -> int:
        n = 0
        with self._lock:
            for f in findings:
                self._execute(
                    f"INSERT INTO data_quality (task_id, snapshot_id, rule, severity, area, item, issue, evidence, "
                    f"recommended_action, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, {self._json}, ?, {self._ts})",
                    (task_id, snapshot_id, f.rule, f.severity, f.area, f.item, f.issue, _dump(f.evidence),
                     f.recommended_action, now_iso()))
                n += 1
        return n

    def list_findings(self, snapshot_id: str, severity: str | None = None) -> list[Finding]:
        sql = ("SELECT rule, severity, area, item, issue, evidence, recommended_action "
               "FROM data_quality WHERE snapshot_id = ?")
        params: list[Any] = [snapshot_id]
        if severity:
            sql += " AND severity = ?"
            params.append(severity)
        rows, _ = self._execute(sql + " ORDER BY id", params)
        return [Finding(rule=r[0], severity=r[1], area=r[2], item=r[3], issue=r[4], evidence=_obj(r[5]),
                        recommended_action=r[6]) for r in rows]


class SqliteStore(Store):
    dialect = "sqlite"

    def __init__(self, path: str = ":memory:") -> None:
        super().__init__()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA foreign_keys = ON")

    def _execute(self, sql, params=()):
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            rows = cur.fetchall() if cur.description else []
            return rows, cur.rowcount

    def _run_script(self, sql):
        with self._lock:
            self._conn.executescript(sql)

    def close(self):
        self._conn.close()


class PostgresStore(Store):
    dialect = "postgres"
    _json = "?::jsonb"
    _ts = "?::timestamptz"

    def __init__(self, url: str) -> None:
        super().__init__()
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("psycopg ontbreekt: installeer met  pip install 'arp[postgres]'") from exc
        self._conn = psycopg.connect(url, autocommit=True)

    def _execute(self, sql, params=()):
        with self._lock:
            with self._conn.cursor() as cur:
                cur.execute(sql.replace("?", "%s"), tuple(params))
                rows = cur.fetchall() if cur.description else []
                return rows, cur.rowcount

    def _run_script(self, sql):
        with self._lock:
            with self._conn.transaction():
                self._conn.execute(sql)

    def close(self):
        self._conn.close()


def open_store(url: str) -> Store:
    """sqlite:///pad of sqlite:///:memory:  |  postgresql://gebruiker:wachtwoord@host:5432/db"""
    if url.startswith("sqlite:///"):
        return SqliteStore(url[len("sqlite:///"):] or ":memory:")
    if url.startswith(("postgresql://", "postgres://")):
        return PostgresStore(url)
    raise ValueError("onbekende database-URL (verwacht sqlite:/// of postgresql://)")
