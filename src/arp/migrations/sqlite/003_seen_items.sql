-- Zelfde structuur als migrations/postgres/003_seen_items.sql.

CREATE TABLE seen_items (
    id         TEXT PRIMARY KEY,
    source     TEXT NOT NULL,
    first_seen TEXT NOT NULL
);
