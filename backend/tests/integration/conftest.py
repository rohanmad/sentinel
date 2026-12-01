from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import asyncpg
import pytest
import redis.asyncio as aioredis

BACKEND = Path(__file__).resolve().parents[2]
ADMIN_URL = os.environ.get(
    "SENTINEL_TEST_ADMIN_URL", "postgresql://sentinel:sentinel@localhost:5433/sentinel"
)
REDIS_URL = os.environ.get("SENTINEL_TEST_REDIS_URL", "redis://localhost:6379/15")
TEST_DB = "sentinel_test"


def with_database(url: str, name: str) -> str:
    return urlunparse(urlparse(url)._replace(path=f"/{name}"))


async def _reachable() -> bool:
    try:
        conn = await asyncpg.connect(ADMIN_URL, timeout=3)
    except (OSError, asyncpg.PostgresError):
        return False
    await conn.close()
    return True


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def database_url() -> str:
    import asyncio

    if not asyncio.run(_reachable()):
        pytest.skip("Postgres not reachable; run `docker compose up -d db redis`")

    async def recreate() -> None:
        conn = await asyncpg.connect(ADMIN_URL)
        try:
            await conn.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
            await conn.execute(f"CREATE DATABASE {TEST_DB}")
        finally:
            await conn.close()

    asyncio.run(recreate())
    url = with_database(ADMIN_URL, TEST_DB)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env={**os.environ, "SENTINEL_DATABASE_URL": url},
        check=True,
        capture_output=True,
    )
    return url


TABLES = "users, areas, alert_rules, outbox, notifications, events, event_snapshots, cell_stats, positions, spoof_reports"


@pytest.fixture
async def pool(database_url):
    from sentinel.storage.db import create_pool

    p = await create_pool(database_url, max_size=5)
    await p.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
    yield p
    await p.close()


@pytest.fixture
async def redis_client():
    r = aioredis.from_url(REDIS_URL)
    await r.flushdb()
    yield r
    await r.aclose()


@pytest.fixture
def settings(database_url):
    from sentinel.config import Settings

    return Settings(
        database_url=database_url,
        redis_url=REDIS_URL,
        allow_private_webhooks=True,
        public_url="https://sentinel.test",
    )
