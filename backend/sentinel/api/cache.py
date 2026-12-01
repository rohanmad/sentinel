from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import orjson
import redis.asyncio as aioredis
from fastapi.responses import Response

from sentinel import metrics

_inflight: dict[str, asyncio.Future[bytes]] = {}


def json_response(body: bytes, status_code: int = 200) -> Response:
    return Response(body, status_code=status_code, media_type="application/json")


async def cached_json(
    redis: aioredis.Redis, key: str, ttl: int, produce: Callable[[], Awaitable[Any]]
) -> Response:
    """Serve pre-serialized JSON from Redis; on a miss, one request per process computes it and the rest wait."""
    family = key.split(":", 2)[1]
    raw = await redis.get(key)
    if raw is not None:
        metrics.CACHE.labels(family, "hit").inc()
        return json_response(raw)
    if (pending := _inflight.get(key)) is not None:
        metrics.CACHE.labels(family, "coalesced").inc()
        return json_response(await asyncio.shield(pending))
    metrics.CACHE.labels(family, "miss").inc()
    future: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    try:
        raw = orjson.dumps(await produce())
        await redis.set(key, raw, ex=ttl)
        future.set_result(raw)
        return json_response(raw)
    except BaseException as exc:
        future.set_exception(exc)
        # Waiters re-raise; mark retrieved so an unobserved failure doesn't log a warning.
        future.exception()
        raise
    finally:
        _inflight.pop(key, None)
