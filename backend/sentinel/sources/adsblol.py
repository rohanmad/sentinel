from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from sentinel.models import Observation
from sentinel.sources.regions import Region

SOURCE = "adsb.lol"


def parse_aircraft(ac: dict[str, Any], now_s: float, source: str = SOURCE) -> Observation | None:
    lat, lon = ac.get("lat"), ac.get("lon")
    hx = ac.get("hex")
    if lat is None or lon is None or not hx:
        return None
    alt = ac.get("alt_baro")
    on_ground = alt == "ground"
    seen_pos = ac.get("seen_pos", ac.get("seen", 0.0)) or 0.0
    flight = (ac.get("flight") or "").strip() or None
    return Observation(
        ts=round(now_s - float(seen_pos), 3),
        hex=hx.lower(),
        lat=float(lat),
        lon=float(lon),
        alt_baro=None if on_ground or alt is None else int(alt),
        on_ground=on_ground,
        nic=ac.get("nic"),
        nac_p=ac.get("nac_p"),
        gps_ok_before=ac.get("gpsOkBefore"),
        pos_type=ac.get("type", "unknown"),
        source=source,
        flight=flight,
        gs=ac.get("gs"),
    )


def parse_response(payload: dict[str, Any], source: str = SOURCE) -> list[Observation]:
    now_s = payload.get("now", time.time() * 1000) / 1000.0
    out = []
    for ac in payload.get("ac", []) or []:
        o = parse_aircraft(ac, now_s, source)
        if o is not None:
            out.append(o)
    return out


class RateLimiter:
    """Token bucket shared by all requests to one upstream host."""

    def __init__(self, rate_per_second: float, burst: int = 1):
        self.rate = rate_per_second
        self.capacity = burst
        self.tokens = float(burst)
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)


class AdsbLolClient:
    def __init__(self, base_url: str, user_agent: str, limiter: RateLimiter, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.limiter = limiter
        self.client = httpx.AsyncClient(
            timeout=timeout, headers={"User-Agent": user_agent, "Accept-Encoding": "gzip"}
        )

    async def fetch_region(self, region: Region) -> dict[str, Any]:
        await self.limiter.acquire()
        url = f"{self.base_url}/v2/lat/{region.lat}/lon/{region.lon}/dist/{region.radius_nm}"
        resp = await self.client.get(url)
        resp.raise_for_status()
        return resp.json()

    async def close(self) -> None:
        await self.client.aclose()
