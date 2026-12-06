"""Opslagfixture: SQLite altijd; PostgreSQL erbij als ARP_TEST_DATABASE_URL gezet is (bv. in CI)."""
import os
import uuid

import pytest

from arp.store import SqliteStore, open_store

PG_URL = os.environ.get("ARP_TEST_DATABASE_URL")
BACKENDS = ["sqlite"] + (["postgres"] if PG_URL else [])


@pytest.fixture(params=BACKENDS)
def store(request):
    if request.param == "sqlite":
        s = SqliteStore(":memory:")
        s.migrate()
        yield s
        s.close()
        return
    import psycopg
    schema = "t_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG_URL, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")
    sep = "&" if "?" in PG_URL else "?"
    s = open_store(f"{PG_URL}{sep}options=-csearch_path%3D{schema}")
    s.migrate()
    yield s
    s.close()
    with psycopg.connect(PG_URL, autocommit=True) as admin:
        admin.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def snapshot(store):
    store.upsert_snapshot("snap1", "test", "2026-12-04T21:42:19Z", "a" * 64, {"k": "v"})
    return "snap1"
