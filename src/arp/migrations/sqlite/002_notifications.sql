-- Zelfde structuur als migrations/postgres/002_notifications.sql.

CREATE TABLE notifications (
    key     TEXT NOT NULL,
    channel TEXT NOT NULL,
    status  TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (key, channel)
);

CREATE TABLE heartbeats (
    name    TEXT PRIMARY KEY,
    beat_at TEXT NOT NULL,
    info    TEXT NOT NULL DEFAULT '{}'
);
