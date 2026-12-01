from __future__ import annotations

import asyncio
import logging
import random
import time

import httpx
import orjson
import redis.asyncio as aioredis

from sentinel import metrics
from sentinel.config import Settings
from sentinel.sources.readsb import SOURCES, RateLimiter, ReadsbClient, SourceSpec
from sentinel.sources.regions import Region, load_regions
from sentinel.storage.redis import connect

log = logging.getLogger("sentinel.poller")

RAW_STREAM = "raw.adsb"
STREAM_MAXLEN = 20_000


class RegionSchedule:
    """Per-region schedule with exponential backoff while a region keeps failing."""

    def __init__(self, region: Region, interval: float):
        self.region = region
        self.interval = interval
        self.next_at = time.monotonic() + random.uniform(0, min(interval, 30))
        self.failures = 0

    def succeeded(self) -> None:
        self.failures = 0
        self.next_at = time.monotonic() + self.interval

    def failed(self) -> None:
        self.failures += 1
        backoff = min(self.interval * 2**self.failures, 900)
        self.next_at = time.monotonic() + backoff * random.uniform(0.8, 1.2)


async def poll_source(
    spec: SourceSpec, regions: tuple[Region, ...], settings: Settings, redis: aioredis.Redis
) -> None:
    rate = spec.requests_per_second
    if settings.max_requests_per_second:
        rate = min(rate, settings.max_requests_per_second)
    client = ReadsbClient(spec, settings.user_agent, RateLimiter(rate))
    # Never schedule a region more often than the source's rate limit can serve every region.
    interval = max(settings.poll_interval_seconds, len(regions) / rate)
    schedules = [RegionSchedule(r, interval) for r in regions]
    log.info("%s: polling %d regions every %.0fs (%.3f req/s)", spec.name, len(regions), interval, rate)

    async def poll(sched: RegionSchedule) -> None:
        t0 = time.perf_counter()
        try:
            payload = await client.fetch_region(sched.region)
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            metrics.POLL_REQUESTS.labels(spec.name, str(code)).inc()
            log.warning("%s %s: HTTP %s", spec.name, sched.region.name, code)
            sched.failed()
            if code == 429:
                pause = float(exc.response.headers.get("retry-after", 60) or 60)
                for s in schedules:
                    s.next_at = max(s.next_at, time.monotonic() + pause)
            return
        except (httpx.HTTPError, ValueError) as exc:
            metrics.POLL_REQUESTS.labels(spec.name, "error").inc()
            log.warning("%s %s: %r", spec.name, sched.region.name, exc)
            sched.failed()
            return
        metrics.POLL_LATENCY.labels(spec.name).observe(time.perf_counter() - t0)
        metrics.POLL_REQUESTS.labels(spec.name, "200").inc()
        aircraft = payload.get("ac") or payload.get("aircraft") or []
        metrics.AIRCRAFT_PER_POLL.observe(len(aircraft))
        await redis.xadd(
            RAW_STREAM,
            {"source": spec.name, "region": sched.region.name, "payload": orjson.dumps(payload)},
            maxlen=STREAM_MAXLEN,
            approximate=True,
        )
        sched.succeeded()

    try:
        while True:
            due = min(schedules, key=lambda s: s.next_at)
            delay = due.next_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            await poll(due)
    finally:
        await client.close()


async def poll_forever(settings: Settings) -> None:
    regions = load_regions(settings.regions)
    names = [s.strip() for s in settings.sources.split(",") if s.strip()]
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        raise SystemExit(f"unknown sources: {unknown}; choose from {sorted(SOURCES)}")
    redis = connect(settings.redis_url)
    try:
        await asyncio.gather(*(poll_source(SOURCES[n], regions, settings, redis) for n in names))
    finally:
        await redis.aclose()
