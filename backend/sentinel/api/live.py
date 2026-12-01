from __future__ import annotations

import asyncio
import contextlib
import logging
from functools import lru_cache

import h3
import orjson
import redis.asyncio as aioredis
from fastapi import WebSocket, WebSocketDisconnect

from sentinel import metrics
from sentinel.services.processor import LIVE_CELLS_KEY, LIVE_CHANNEL, LIVE_EVENTS_KEY, LIVE_STATS_KEY

log = logging.getLogger("sentinel.live")

BBox = tuple[float, float, float, float]


@lru_cache(maxsize=200_000)
def cell_center(cell: str) -> tuple[float, float]:
    return h3.cell_to_latlng(cell)


def in_bbox(cell: str, bbox: BBox | None) -> bool:
    if bbox is None:
        return True
    lat, lon = cell_center(cell)
    w, s, e, n = bbox
    if not s <= lat <= n:
        return False
    return w <= lon <= e if w <= e else (lon >= w or lon <= e)


class Client:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.bbox: BBox | None = None
        # Holds at most one pending frame: a slow client skips stale ticks instead of growing a backlog.
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1)

    def offer(self, frame: bytes) -> None:
        if self.queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
        self.queue.put_nowait(frame)


def frame_for(snapshot: dict, bbox: BBox | None) -> bytes:
    cells = [c for c in snapshot.get("cells", []) if in_bbox(c["cell"], bbox)]
    return orjson.dumps({**snapshot, "cells": cells, "bbox": bbox})


class LiveHub:
    """One Redis subscription per API process, fanned out to WebSocket clients by viewport."""

    def __init__(self, redis: aioredis.Redis, pubsub_redis: aioredis.Redis):
        self.redis = redis
        self.pubsub_redis = pubsub_redis
        self.clients: set[Client] = set()
        self.snapshot: dict | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        while True:
            try:
                pubsub = self.pubsub_redis.pubsub()
                await pubsub.subscribe(LIVE_CHANNEL)
                async for msg in pubsub.listen():
                    if msg["type"] != "message":
                        continue
                    snapshot = orjson.loads(msg["data"])
                    self.snapshot = snapshot
                    for client in list(self.clients):
                        client.offer(frame_for(snapshot, client.bbox))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("live subscription failed; retrying")
                await asyncio.sleep(2)

    async def latest(self) -> dict:
        """The last published snapshot, held in memory; Redis is only read before the first publish."""
        if self.snapshot is None:
            self.snapshot = await self.current()
        return self.snapshot

    async def current(self) -> dict:
        cells, events, stats = await self.redis.mget(LIVE_CELLS_KEY, LIVE_EVENTS_KEY, LIVE_STATS_KEY)
        c = orjson.loads(cells) if cells else {"at": None, "resolution": None, "cells": []}
        return {
            "type": "snapshot",
            "at": c["at"],
            "resolution": c["resolution"],
            "cells": c["cells"],
            "events": orjson.loads(events) if events else [],
            "stats": orjson.loads(stats) if stats else {},
        }

    async def serve(self, ws: WebSocket) -> None:
        await ws.accept()
        client = Client(ws)
        try:
            client.bbox = parse_bbox_param(ws.query_params.get("bbox"))
        except ValueError:
            await ws.close(code=1008, reason="invalid bbox")
            return
        self.clients.add(client)
        metrics.WS_CLIENTS.inc()
        client.offer(frame_for(await self.latest(), client.bbox))

        async def reader() -> None:
            while True:
                msg = orjson.loads(await ws.receive_text())
                if "bbox" in msg:
                    try:
                        client.bbox = parse_bbox_list(msg["bbox"])
                    except ValueError:
                        continue
                    client.offer(frame_for(await self.latest(), client.bbox))

        async def writer() -> None:
            while True:
                frame = await client.queue.get()
                await ws.send_text(frame.decode())
                metrics.WS_MESSAGES.inc()

        tasks = [asyncio.create_task(reader()), asyncio.create_task(writer())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                    await t
            self.clients.discard(client)
            metrics.WS_CLIENTS.dec()


def parse_bbox_list(values) -> BBox | None:
    if values is None:
        return None
    w, s, e, n = (float(v) for v in values)
    if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= n <= 90):
        raise ValueError("bbox out of range")
    return w, s, e, n


def parse_bbox_param(value: str | None) -> BBox | None:
    if not value:
        return None
    return parse_bbox_list(value.split(","))
