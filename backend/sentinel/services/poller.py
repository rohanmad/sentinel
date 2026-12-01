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
from sentinel.sources.adsblol import SOURCE, AdsbLolClient, RateLimiter
from sentinel.sources.regions import Region, load_regions

log = logging.getLogger("sentinel.poller")

RAW_STREAM = "raw.adsb"
STREAM_MAXLEN = 20_000


class RegionSchedule:
    """Per-region schedule with exponential backoff while a region keeps failing."""

    def __init__(self, region: Region, interval: float):
        self.region = region
        self.interval = interval
        self.next_at = time.monotonic() + random.uniform(0, interval)
        self.failures = 0

    def succeeded(self) -> None:
        self.failures = 0
        self.next_at = time.monotonic() + self.interval

    def failed(self) -> None:
        self.failures += 1
        backoff = min(self.interval * 2**self.failures, 900)
        self.next_at = time.monotonic() + backoff * random.uniform(0.8, 1.2)


async def poll_forever(settings: Settings) -> None:
    regions = load_regions(settings.regions)
    redis = aioredis.from_url(settings.redis_url)
    limiter = RateLimiter(settings.max_requests_per_second)
    client = AdsbLolClient(settings.adsb_base_url, settings.user_agent, limiter)
    # Never ask for a region more often than the shared rate limit can serve every region.
    interval = max(settings.poll_interval_seconds, len(regions) / settings.max_requests_per_second)
    schedules = [RegionSchedule(r, interval) for r in regions]
    log.info("polling %d regions every %.0fs", len(regions), interval)

    async def poll(sched: RegionSchedule) -> None:
        t0 = time.perf_counter()
        try:
            payload = await client.fetch_region(sched.region)
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            metrics.POLL_REQUESTS.labels(SOURCE, str(code)).inc()
            log.warning("%s: HTTP %s", sched.region.name, code)
            sched.failed()
            if code == 429:
                for s in schedules:
                    s.next_at = max(s.next_at, time.monotonic() + 60)
            return
        except (httpx.HTTPError, ValueError) as exc:
            metrics.POLL_REQUESTS.labels(SOURCE, "error").inc()
            log.warning("%s: %s", sched.region.name, exc)
            sched.failed()
            return
        metrics.POLL_LATENCY.labels(SOURCE).observe(time.perf_counter() - t0)
        metrics.POLL_REQUESTS.labels(SOURCE, "200").inc()
        aircraft = payload.get("ac") or []
        metrics.AIRCRAFT_PER_POLL.observe(len(aircraft))
        await redis.xadd(
            RAW_STREAM,
            {"source": SOURCE, "region": sched.region.name, "payload": orjson.dumps(payload)},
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
        await redis.aclose()
