-- Meldingen (één per sleutel en kanaal, zodat een melding nooit dubbel verstuurd wordt) en heartbeats van de service.

CREATE TABLE notifications (
    key     TEXT NOT NULL,                  -- bv. 'msg:12' of 'task:<id>:failed'
    channel TEXT NOT NULL,                  -- bv. 'email', 'ntfy', 'log'
    status  TEXT NOT NULL,                  -- 'sent'
    sent_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (key, channel)
);

CREATE TABLE heartbeats (
    name    TEXT PRIMARY KEY,
    beat_at TIMESTAMPTZ NOT NULL,
    info    JSONB NOT NULL DEFAULT '{}'::jsonb
);
