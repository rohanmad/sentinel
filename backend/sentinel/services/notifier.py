from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import UTC, datetime, timedelta

import asyncpg
import httpx

from sentinel import metrics
from sentinel.api.targets import TargetError, validate_target
from sentinel.config import Settings
from sentinel.storage.db import create_pool

log = logging.getLogger("sentinel.notifier")

NOTIFY_CHANGES = {"opened", "escalated", "closed"}
SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2}
LEASE_SECONDS = 60


def format_message(change: str, event: dict, public_url: str) -> str:
    kind = event["kind"]
    region = event.get("region") or "unnamed area"
    link = f"{public_url.rstrip('/')}/events/{event['id']}"
    if change == "closed":
        return f"[Sentinel] {kind} event near {region} has ended (peak {event['peak_pct_bad']:.0f}% degraded). {link}"
    verb = "detected" if change == "opened" else "escalated to"
    return (
        f"[Sentinel] {event['severity'].upper()} {kind} {verb} near {region}: "
        f"{event['current_pct_bad']:.0f}% of aircraft degraded, {event['affected_aircraft']} affected, "
        f"{len(event['cells'])} cells. {link}"
    )


def build_request(channel: str, change: str, event: dict, public_url: str) -> dict:
    text = format_message(change, event, public_url)
    if channel == "discord":
        return {"content": text[:1900]}
    return {"text": text, "change": change, "event": {k: v for k, v in event.items() if k != "cells"}}


async def fan_out(conn: asyncpg.Connection, settings: Settings) -> int:
    """Turn outbox rows into per-rule notifications. Idempotency keys make re-runs harmless."""
    created = 0
    async with conn.transaction():
        rows = await conn.fetch(
            "SELECT id, topic, payload FROM outbox WHERE processed_at IS NULL ORDER BY id "
            "LIMIT 200 FOR UPDATE SKIP LOCKED"
        )
        for row in rows:
            payload = row["payload"]
            change = payload["change"]
            event = payload["event"]
            if change in NOTIFY_CHANGES:
                rules = await conn.fetch(
                    """
                    SELECT r.id, r.channel, r.min_severity
                    FROM alert_rules r
                    JOIN areas a ON a.id = r.area_id
                    JOIN events e ON e.id = $1
                    WHERE r.enabled AND $2 = ANY (r.kinds) AND ST_Intersects(a.geom, e.footprint)
                    """,
                    event["id"],
                    event["kind"],
                )
                for rule in rules:
                    if SEVERITY_RANK[event["severity"]] < SEVERITY_RANK[rule["min_severity"]]:
                        continue
                    if change == "closed":
                        notified = await conn.fetchval(
                            "SELECT 1 FROM notifications WHERE rule_id = $1 AND event_id = $2 LIMIT 1",
                            rule["id"],
                            event["id"],
                        )
                        if not notified:
                            continue
                    key = f"{rule['id']}:{event['id']}:{change}:{event['severity']}"
                    body = build_request(rule["channel"], change, event, settings.public_url)
                    status = await conn.execute(
                        """
                        INSERT INTO notifications (rule_id, event_id, change, payload, idempotency_key, event_time)
                        VALUES ($1, $2, $3, $4, $5, to_timestamp($6))
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """,
                        rule["id"],
                        event["id"],
                        change,
                        body,
                        key,
                        payload["at"],
                    )
                    created += int(status.endswith("1"))
            await conn.execute("UPDATE outbox SET processed_at = now() WHERE id = $1", row["id"])
    return created


async def deliver_due(pool: asyncpg.Pool, client: httpx.AsyncClient, settings: Settings) -> int:
    async with pool.acquire() as conn:
        # Lease rows so concurrent notifiers never send the same notification.
        due = await conn.fetch(
            """
            UPDATE notifications n SET next_attempt_at = now() + make_interval(secs => $1)
            FROM alert_rules r
            WHERE n.rule_id = r.id AND n.id IN (
                SELECT id FROM notifications
                WHERE status = 'pending' AND next_attempt_at <= now()
                ORDER BY next_attempt_at LIMIT 50 FOR UPDATE SKIP LOCKED
            )
            RETURNING n.id, n.payload, n.attempts, n.event_time, r.channel, r.target
            """,
            LEASE_SECONDS,
        )

    async def send(row) -> None:
        try:
            # Re-resolve on every send: a hostname that was public at rule creation can be re-pointed inward.
            await validate_target(row["channel"], row["target"], settings.allow_private_webhooks)
            resp = await client.post(row["target"], json=row["payload"])
            resp.raise_for_status()
        except (httpx.HTTPError, TargetError) as exc:
            attempts = row["attempts"] + 1
            dead = attempts >= settings.notifier_max_attempts
            delay = min(5 * 2**attempts, 3600) * random.uniform(0.8, 1.2)
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE notifications SET attempts = $2, last_error = $3, status = $4, "
                    "next_attempt_at = $5 WHERE id = $1",
                    row["id"],
                    attempts,
                    str(exc)[:500],
                    "dead" if dead else "pending",
                    datetime.now(UTC) + timedelta(seconds=delay),
                )
            metrics.NOTIFICATIONS.labels(row["channel"], "dead" if dead else "retry").inc()
            log.warning("notification %s failed (attempt %d): %s", row["id"], attempts, exc)
            return
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE notifications SET status = 'sent', sent_at = now(), attempts = attempts + 1 WHERE id = $1",
                row["id"],
            )
        metrics.NOTIFICATIONS.labels(row["channel"], "sent").inc()
        metrics.NOTIFICATION_LATENCY.observe(max(0.0, time.time() - row["event_time"].timestamp()))

    await asyncio.gather(*(send(r) for r in due))
    return len(due)


async def run_notifier(settings: Settings) -> None:
    pool = await create_pool(settings.database_url)
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": settings.user_agent}) as client:
        try:
            while True:
                async with pool.acquire() as conn:
                    await fan_out(conn, settings)
                sent = await deliver_due(pool, client, settings)
                if not sent:
                    await asyncio.sleep(settings.notifier_poll_seconds)
        finally:
            await pool.close()
