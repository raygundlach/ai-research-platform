-- Reeds verwerkte nieuwsberichten: een bericht gaat nooit twee keer naar het (betaalde) model.

CREATE TABLE seen_items (
    id         TEXT PRIMARY KEY,            -- sha256[:16] van de link
    source     TEXT NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL
);
