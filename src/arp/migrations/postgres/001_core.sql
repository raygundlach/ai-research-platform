-- Kern van het platform: snapshots, taken, agent-runs, berichten en datakwaliteit.
-- Logisch ontwerp uit de overdracht; marktdata/nieuws/research-domeinen komen in latere migraties.

CREATE TABLE snapshots (
    id           TEXT PRIMARY KEY,           -- vast ID van de bronsnapshot (bv. sha256-prefix)
    source       TEXT NOT NULL,              -- bv. 'ai-marktdata/report_input.json'
    generated_at TIMESTAMPTZ,
    sha256       TEXT,
    meta         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL
);

CREATE TABLE tasks (
    id              TEXT PRIMARY KEY,
    type            TEXT NOT NULL,
    snapshot_id     TEXT NOT NULL REFERENCES snapshots(id),
    requested_by    TEXT NOT NULL,
    status          TEXT NOT NULL,           -- pending, running, completed, failed, timeout, blocked_quota
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    result          JSONB,
    error           TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    deadline_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL
);
CREATE INDEX tasks_status_idx ON tasks(status);

CREATE TABLE agent_runs (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id     TEXT NOT NULL REFERENCES tasks(id),
    agent       TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    error       TEXT
);
CREATE INDEX agent_runs_agent_day_idx ON agent_runs(agent, started_at);

CREATE TABLE agent_messages (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id    TEXT NOT NULL REFERENCES tasks(id),
    sender     TEXT NOT NULL,
    recipient  TEXT NOT NULL,
    kind       TEXT NOT NULL,
    round      INTEGER NOT NULL DEFAULT 0,
    trust      TEXT NOT NULL DEFAULT 'untrusted',   -- berichten van agents zijn data, nooit instructies
    content    JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX agent_messages_task_idx ON agent_messages(task_id, id);

CREATE TABLE data_quality (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id            TEXT NOT NULL REFERENCES tasks(id),
    snapshot_id        TEXT NOT NULL REFERENCES snapshots(id),
    rule               TEXT NOT NULL,
    severity           TEXT NOT NULL,        -- blocker, warning, info
    area               TEXT NOT NULL,
    item               TEXT,
    issue              TEXT NOT NULL,
    evidence           JSONB NOT NULL DEFAULT '{}'::jsonb,
    recommended_action TEXT,
    created_at         TIMESTAMPTZ NOT NULL
);
CREATE INDEX data_quality_snapshot_idx ON data_quality(snapshot_id, severity);
