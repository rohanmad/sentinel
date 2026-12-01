"""Clients for community ADS-B networks that serve readsb-format JSON."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx

from sentinel.models import Observation
from sentinel.sources.regions import Region


@dataclass(frozen=True, slots=True)
class SourceSpec:
    name: str
    url_template: str
    # Default polite request rate; the upstream's published limit is noted alongside.
    requests_per_second: float
    notes: str = ""


SOURCES: dict[str, SourceSpec] = {
    "adsb.fi": SourceSpec(
        "adsb.fi",
        "https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{dist}",
        0.5,
        "Open data API, limited to 1 request/s; non-commercial use.",
    ),
    "adsb.lol": SourceSpec(
        "adsb.lol",
        "https://api.adsb.lol/v2/lat/{lat}/lon/{lon}/dist/{dist}",
        500 / 86400,
        "ODbL 1.0; keyless clients are limited to 500 requests/day.",
    ),
}


def parse_aircraft(ac: dict[str, Any], now_s: float, source: str) -> Observation | None:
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


def parse_response(payload: dict[str, Any], source: str) -> list[Observation]:
    now = payload.get("now") or time.time()
    now_s = now / 1000.0 if now > 1e11 else float(now)  # adsb.lol sends ms, adsb.fi seconds
    aircraft = payload.get("ac") or payload.get("aircraft") or []
    out = []
    for ac in aircraft:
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


class ReadsbClient:
    def __init__(self, spec: SourceSpec, user_agent: str, limiter: RateLimiter, timeout: float = 15.0):
        self.spec = spec
        self.limiter = limiter
        self.client = httpx.AsyncClient(timeout=timeout, headers={"User-Agent": user_agent})

    async def fetch_region(self, region: Region) -> dict[str, Any]:
        await self.limiter.acquire()
        url = self.spec.url_template.format(lat=region.lat, lon=region.lon, dist=region.radius_nm)
        resp = await self.client.get(url)
        resp.raise_for_status()
        return resp.json()

    async def close(self) -> None:
        await self.client.aclose()
