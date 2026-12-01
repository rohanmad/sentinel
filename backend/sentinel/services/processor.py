from __future__ import annotations

import logging
import pickle
import socket
import time

import asyncpg
import orjson
import redis.asyncio as aioredis
from redis.exceptions import ResponseError

from sentinel import metrics
from sentinel.config import Settings, get_detection_settings
from sentinel.detection.processor import Processor, TickResult
from sentinel.detection.tracker import Vote
from sentinel.models import EventKind, Observation, SpoofReport
from sentinel.services.poller import RAW_STREAM
from sentinel.sources.readsb import parse_response
from sentinel.sources.regions import load_regions
from sentinel.storage import repository as repo
from sentinel.storage.db import create_pool
from sentinel.storage.redis import connect

log = logging.getLogger("sentinel.processor")

GROUP = "processor"
STATE_KEY = "processor:state"
# Bump when pickled detector classes change shape: slotted dataclasses restore fields by position,
# so an old checkpoint would load into the wrong fields instead of failing.
STATE_VERSION = 2
LIVE_CHANNEL = "live"
LIVE_CELLS_KEY = "live:cells"
LIVE_EVENTS_KEY = "live:events"
LIVE_STATS_KEY = "live:stats"


def live_snapshot(result: TickResult, proc: Processor, extra: dict) -> dict:
    cells = [
        {"cell": c.cell, "total": c.total, "bad": c.bad, "pct_bad": c.pct_bad, "spoofed": c.spoofed}
        for c in result.cells.values()
    ]
    events = [repo.event_payload(e) for e in proc.jamming.active() + proc.spoofing.active()]
    return {
        "type": "tick",
        "at": result.now,
        "resolution": proc.s.h3_resolution,
        "cells": cells,
        "events": events,
        "changes": [{"change": str(ch.change), "id": ch.event.id} for ch in result.changes],
        "stats": {
            "tracked_aircraft": len(proc.tracker.states),
            "cells": len(cells),
            "active_events": len(events),
            **extra,
        },
    }


class ProcessorService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.det = get_detection_settings()
        self.consumer = socket.gethostname()
        self.proc: Processor | None = None
        self.pending_obs: list[Observation] = []
        self.pending_votes: list[Vote] = []
        self.pending_spoofs: list[SpoofReport] = []
        self.pending_ids: list[bytes] = []

    async def restore(self, redis: aioredis.Redis, pool: asyncpg.Pool) -> Processor:
        raw = await redis.get(STATE_KEY)
        regions = load_regions(self.settings.regions)
        if raw:
            try:
                saved = pickle.loads(raw)
                if isinstance(saved, tuple) and saved[0] == STATE_VERSION:
                    proc = saved[1]
                    if isinstance(proc, Processor) and proc.s == self.det:
                        proc.regions = regions
                        log.info(
                            "restored state: %d aircraft, %d cells",
                            len(proc.tracker.states),
                            len(proc.aggregator.votes),
                        )
                        return proc
                log.warning("discarding processor state from another version or detection config")
            except Exception:
                log.exception("discarding unreadable processor state")
        async with pool.acquire() as conn:
            closed = await repo.close_orphaned_events(conn, time.time())
        if closed:
            log.info("closed %d events left open by the previous processor", closed)
        return Processor(self.det, regions)

    async def run(self) -> None:
        redis = connect(self.settings.redis_url)
        pool = await create_pool(self.settings.database_url)
        try:
            await redis.xgroup_create(RAW_STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self.proc = await self.restore(redis, pool)
        next_tick = time.time() + self.settings.tick_seconds
        stream_id = "0"  # first drain anything delivered to us before a restart
        try:
            while True:
                block = min(5000, max(1, int((next_tick - time.time()) * 1000)))
                resp = await redis.xreadgroup(
                    GROUP, self.consumer, {RAW_STREAM: stream_id}, count=50, block=block
                )
                messages = resp[0][1] if resp else []
                if stream_id == "0" and not messages:
                    stream_id = ">"
                for msg_id, fields in messages:
                    self.handle(msg_id, fields)
                if time.time() >= next_tick:
                    now = time.time()
                    await self.tick(now, pool, redis)
                    next_tick = now + self.settings.tick_seconds
        finally:
            await pool.close()
            await redis.aclose()

    def handle(self, msg_id: bytes, fields: dict) -> None:
        payload = orjson.loads(fields[b"payload"])
        source = fields.get(b"source", b"unknown").decode()
        result = self.proc.ingest(parse_response(payload, source))
        self.pending_obs.extend(result.accepted)
        self.pending_votes.extend(result.votes)
        self.pending_spoofs.extend(result.spoofs)
        self.pending_ids.append(msg_id)
        metrics.OBS_DUPLICATES.inc(result.duplicates)
        metrics.OBS_INGESTED.labels("good").inc(result.good)
        metrics.OBS_INGESTED.labels("bad").inc(result.bad)
        metrics.OBS_INGESTED.labels("none").inc(len(result.accepted) - result.good - result.bad)

    async def tick(self, now: float, pool, redis: aioredis.Redis) -> None:
        t0 = time.perf_counter()
        result = self.proc.tick(now)
        for o in self.pending_obs:
            metrics.DATA_AGE.observe(max(0.0, now - o.ts))

        obs, votes, spoofs = self.pending_obs, self.pending_votes, self.pending_spoofs
        async with pool.acquire() as conn:
            for i in range(0, len(obs), self.settings.positions_batch_size):
                j = i + self.settings.positions_batch_size
                await repo.copy_positions(conn, obs[i:j], votes[i:j])
            await repo.insert_cell_stats(conn, now, result.cells)
            await repo.insert_spoofs(conn, spoofs)
            await repo.record_event_changes(conn, now, result.changes)
        metrics.POSITIONS_WRITTEN.inc(len(obs))

        if self.pending_ids:
            await redis.xack(RAW_STREAM, GROUP, *self.pending_ids)
        snapshot = live_snapshot(result, self.proc, {"observations_last_tick": len(obs)})
        data = orjson.dumps(snapshot)
        async with redis.pipeline(transaction=False) as p:
            p.set(
                LIVE_CELLS_KEY,
                orjson.dumps({"at": now, "resolution": snapshot["resolution"], "cells": snapshot["cells"]}),
            )
            p.set(LIVE_EVENTS_KEY, orjson.dumps(snapshot["events"]))
            p.set(LIVE_STATS_KEY, orjson.dumps({"at": now, **snapshot["stats"]}))
            p.set(STATE_KEY, pickle.dumps((STATE_VERSION, self.proc)))
            p.publish(LIVE_CHANNEL, data)
            await p.execute()

        for ch in result.changes:
            metrics.EVENT_CHANGES.labels(str(ch.event.kind), str(ch.change)).inc()
            if str(ch.change) != "updated":
                log.info(
                    "event %s %s %s region=%s cells=%d peak=%.1f%%",
                    ch.event.kind,
                    ch.change,
                    ch.event.id,
                    ch.event.region,
                    len(ch.event.cells),
                    ch.event.peak_pct_bad,
                )
        metrics.CELLS.set(len(result.cells))
        metrics.TRACKED_AIRCRAFT.set(len(self.proc.tracker.states))
        metrics.ACTIVE_EVENTS.labels(EventKind.JAMMING).set(len(self.proc.jamming.active()))
        metrics.ACTIVE_EVENTS.labels(EventKind.SPOOFING).set(len(self.proc.spoofing.active()))
        info = await redis.xpending(RAW_STREAM, GROUP)
        metrics.STREAM_LAG.set(info["pending"] if info else 0)
        metrics.TICK_DURATION.observe(time.perf_counter() - t0)
        log.info(
            "tick: %d obs, %d cells, %d aircraft, %d changes, %.0f ms",
            len(obs),
            len(result.cells),
            len(self.proc.tracker.states),
            len(result.changes),
            (time.perf_counter() - t0) * 1000,
        )

        self.pending_obs, self.pending_votes, self.pending_spoofs, self.pending_ids = [], [], [], []


async def run_processor(settings: Settings) -> None:
    await ProcessorService(settings).run()
