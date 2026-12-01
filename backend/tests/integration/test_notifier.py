from __future__ import annotations

import json
import time

import httpx
import pytest

from sentinel.detection.events import Change
from sentinel.models import EventStatus
from sentinel.services.notifier import deliver_due, fan_out
from sentinel.storage.repository import close_orphaned_events

from .helpers import make_event, record


@pytest.fixture
async def rule(pool):
    """A user watching a 120 nm circle around Kaliningrad, alerting on medium+ jamming."""
    user_id = await pool.fetchval(
        "INSERT INTO users (email, api_key_hash) VALUES ('ops@example.com', 'h') RETURNING id"
    )
    area_id = await pool.fetchval(
        """
        INSERT INTO areas (user_id, name, geom)
        VALUES ($1, 'Kaliningrad', ST_Buffer(ST_SetSRID(ST_MakePoint(20.5, 54.7), 4326)::geography, 222240)::geometry)
        RETURNING id
        """,
        user_id,
    )
    return await pool.fetchval(
        """
        INSERT INTO alert_rules (user_id, area_id, kinds, min_severity, channel, target)
        VALUES ($1, $2, '{jamming}', 'medium', 'webhook', 'http://hooks.test/sentinel') RETURNING id
        """,
        user_id,
        area_id,
    )


class Receiver:
    def __init__(self, status: int = 200):
        self.status = status
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        return httpx.Response(self.status)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


async def run_fan_out(pool, settings) -> int:
    async with pool.acquire() as conn:
        return await fan_out(conn, settings)


async def notifications(pool) -> list[dict]:
    return [dict(r) for r in await pool.fetch("SELECT * FROM notifications ORDER BY id")]


async def test_event_in_area_is_delivered_once(pool, settings, rule):
    await record(pool, make_event("evt_k", 54.8, 20.3, pct_bad=40))
    assert await run_fan_out(pool, settings) == 1

    receiver = Receiver()
    async with receiver.client() as client:
        assert await deliver_due(pool, client, settings) == 1
        assert await deliver_due(pool, client, settings) == 0

    [body] = receiver.requests
    assert body["change"] == "opened"
    assert "HIGH jamming detected near Test Region" in body["text"]
    assert "https://sentinel.test/events/evt_k" in body["text"]
    [n] = await notifications(pool)
    assert n["status"] == "sent" and n["attempts"] == 1


async def test_fan_out_is_idempotent(pool, settings, rule):
    event = make_event("evt_k", 54.8, 20.3, pct_bad=40)
    await record(pool, event)
    await record(pool, event)  # Duplicate outbox row, e.g. a processor retry after a crash.
    assert await run_fan_out(pool, settings) == 1
    assert await run_fan_out(pool, settings) == 0
    assert len(await notifications(pool)) == 1


async def test_rule_filters(pool, settings, rule):
    await record(pool, make_event("evt_far", 26.5, 52.0, pct_bad=40))  # outside the area
    await record(pool, make_event("evt_low", 54.8, 20.3, pct_bad=1.0))  # below min severity
    await record(pool, make_event("evt_upd", 54.8, 20.3), Change.UPDATED)  # updates are not notified
    assert await run_fan_out(pool, settings) == 0
    remaining = await pool.fetchval("SELECT count(*) FROM outbox WHERE processed_at IS NULL")
    assert remaining == 0


async def test_close_only_notifies_rules_that_saw_the_open(pool, settings, rule):
    closed = make_event("evt_silent", 54.8, 20.3, status=EventStatus.CLOSED)
    await record(pool, closed, Change.CLOSED)
    assert await run_fan_out(pool, settings) == 0

    await record(pool, make_event("evt_seen", 54.8, 20.3))
    await record(pool, make_event("evt_seen", 54.8, 20.3, status=EventStatus.CLOSED), Change.CLOSED)
    assert await run_fan_out(pool, settings) == 2
    changes = [n["change"] for n in await notifications(pool)]
    assert changes == ["opened", "closed"]


async def test_orphaned_events_close_and_notify(pool, settings, rule):
    await record(pool, make_event("evt_orphan", 54.8, 20.3, pct_bad=40))
    await record(pool, make_event("evt_done", 54.9, 20.4, status=EventStatus.CLOSED), Change.CLOSED)
    async with pool.acquire() as conn:
        assert await close_orphaned_events(conn, time.time()) == 1
    assert await pool.fetchval("SELECT status FROM events WHERE id = 'evt_orphan'") == "closed"

    await run_fan_out(pool, settings)
    receiver = Receiver()
    async with receiver.client() as client:
        await deliver_due(pool, client, settings)
    assert [b["change"] for b in receiver.requests] == ["opened", "closed"]
    assert "near Test Region has ended (peak 40% degraded)" in receiver.requests[1]["text"]


async def test_failed_delivery_backs_off_then_dies(pool, settings, rule):
    await record(pool, make_event("evt_k", 54.8, 20.3, pct_bad=40))
    await run_fan_out(pool, settings)

    receiver = Receiver(status=503)
    async with receiver.client() as client:
        assert await deliver_due(pool, client, settings) == 1
        [n] = await notifications(pool)
        assert n["status"] == "pending" and n["attempts"] == 1 and "503" in n["last_error"]
        # Backoff: nothing is due right after a failure.
        assert await deliver_due(pool, client, settings) == 0

        await pool.execute(
            "UPDATE notifications SET next_attempt_at = now(), attempts = $1",
            settings.notifier_max_attempts - 1,
        )
        await deliver_due(pool, client, settings)
    [n] = await notifications(pool)
    assert n["status"] == "dead"


async def test_delivery_revalidates_targets(pool, settings, rule):
    await record(pool, make_event("evt_k", 54.8, 20.3, pct_bad=40))
    await run_fan_out(pool, settings)
    strict = settings.model_copy(update={"allow_private_webhooks": False})
    receiver = Receiver()
    async with receiver.client() as client:
        await deliver_due(pool, client, strict)
    assert receiver.requests == []
    [n] = await notifications(pool)
    assert n["attempts"] == 1 and "https" in n["last_error"]
