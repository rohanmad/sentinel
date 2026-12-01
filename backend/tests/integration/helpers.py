from __future__ import annotations

import time

import h3

from sentinel.detection.events import Change, EventChange
from sentinel.models import Event, EventKind, EventStatus
from sentinel.storage.repository import record_event_changes


def make_event(
    event_id: str,
    lat: float,
    lon: float,
    pct_bad: float = 30.0,
    kind: EventKind = EventKind.JAMMING,
    status: EventStatus = EventStatus.ACTIVE,
    ring: int = 1,
    region: str | None = "Test Region",
) -> Event:
    now = time.time()
    cells = set(h3.grid_disk(h3.latlng_to_cell(lat, lon, 4), ring))
    return Event(
        id=event_id,
        kind=kind,
        status=status,
        opened_at=now - 120,
        updated_at=now,
        confirmed_at=now - 60,
        closed_at=now if status == EventStatus.CLOSED else None,
        cells=cells,
        peak_pct_bad=pct_bad,
        current_pct_bad=pct_bad,
        affected_aircraft={f"a{i:05x}" for i in range(4)},
        max_affected=4,
        region=region,
    )


async def record(pool, event: Event, change: Change = Change.OPENED, at: float | None = None) -> None:
    async with pool.acquire() as conn:
        await record_event_changes(conn, at or time.time(), [EventChange(change, event)])
