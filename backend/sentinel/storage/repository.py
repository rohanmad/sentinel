from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import asyncpg
import h3
import orjson

from sentinel.detection.events import EventChange
from sentinel.detection.processor import centroid
from sentinel.detection.tracker import Vote
from sentinel.models import CellStat, Event, Observation, SpoofReport

POSITION_COLUMNS = (
    "time",
    "hex",
    "lat",
    "lon",
    "alt_baro",
    "on_ground",
    "nic",
    "nac_p",
    "gps_ok_before",
    "pos_type",
    "source",
    "flight",
    "gs",
    "vote",
)


def ts(epoch: float | None) -> datetime | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, UTC)


def footprint_geojson(cells: set[str] | list[str]) -> str | None:
    if not cells:
        return None
    return orjson.dumps(h3.cells_to_geo(list(cells))).decode()


async def copy_positions(conn: asyncpg.Connection, observations: list[Observation], votes: list[Vote]) -> int:
    records = [
        (
            ts(o.ts),
            o.hex,
            o.lat,
            o.lon,
            o.alt_baro,
            o.on_ground,
            o.nic,
            o.nac_p,
            ts(o.gps_ok_before),
            o.pos_type,
            o.source,
            o.flight,
            o.gs,
            int(v),
        )
        for o, v in zip(observations, votes, strict=True)
    ]
    if records:
        await conn.copy_records_to_table("positions", records=records, columns=POSITION_COLUMNS)
    return len(records)


async def insert_cell_stats(conn: asyncpg.Connection, now: float, cells: dict[str, CellStat]) -> int:
    t = ts(now)
    records = [(t, c.cell, c.total, c.bad, c.pct_bad, c.spoofed) for c in cells.values()]
    if records:
        await conn.copy_records_to_table(
            "cell_stats", records=records, columns=("time", "cell", "total", "bad", "pct_bad", "spoofed")
        )
    return len(records)


async def insert_spoofs(conn: asyncpg.Connection, spoofs: list[SpoofReport]) -> None:
    if not spoofs:
        return
    await conn.copy_records_to_table(
        "spoof_reports",
        records=[
            (ts(s.ts), s.hex, s.from_lat, s.from_lon, s.to_lat, s.to_lon, s.implied_speed_kt, s.jump_nm)
            for s in spoofs
        ],
        columns=("time", "hex", "from_lat", "from_lon", "to_lat", "to_lon", "implied_speed_kt", "jump_nm"),
    )


def event_payload(e: Event) -> dict[str, Any]:
    lat, lon = centroid(e.cells) if e.cells else (None, None)
    return {
        "id": e.id,
        "kind": str(e.kind),
        "status": str(e.status),
        "severity": str(e.severity),
        "region": e.region,
        "opened_at": e.opened_at,
        "confirmed_at": e.confirmed_at,
        "updated_at": e.updated_at,
        "closed_at": e.closed_at,
        "peak_pct_bad": e.peak_pct_bad,
        "current_pct_bad": e.current_pct_bad,
        "max_affected": e.max_affected,
        "affected_aircraft": len(e.affected_aircraft),
        "cells": sorted(e.cells),
        "centroid": [lon, lat] if lat is not None else None,
        "merged_into": e.merged_into,
    }


UPSERT_EVENT = """
INSERT INTO events (id, kind, status, region, opened_at, confirmed_at, updated_at, closed_at,
                    peak_pct_bad, current_pct_bad, max_affected, affected_aircraft, severity, cells,
                    footprint, centroid, merged_into)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
        ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON($15), 4326)),
        ST_SetSRID(ST_MakePoint($16, $17), 4326), $18)
ON CONFLICT (id) DO UPDATE SET
    status = EXCLUDED.status, region = COALESCE(events.region, EXCLUDED.region),
    confirmed_at = EXCLUDED.confirmed_at, updated_at = EXCLUDED.updated_at, closed_at = EXCLUDED.closed_at,
    peak_pct_bad = EXCLUDED.peak_pct_bad, current_pct_bad = EXCLUDED.current_pct_bad,
    max_affected = EXCLUDED.max_affected, affected_aircraft = EXCLUDED.affected_aircraft,
    severity = EXCLUDED.severity, cells = EXCLUDED.cells,
    footprint = COALESCE(EXCLUDED.footprint, events.footprint),
    centroid = COALESCE(EXCLUDED.centroid, events.centroid), merged_into = EXCLUDED.merged_into
"""


async def close_orphaned_events(conn: asyncpg.Connection, now: float) -> int:
    """Close events a previous processor left open; a fresh detector can't track or close them."""
    async with conn.transaction():
        rows = await conn.fetch(
            """
            UPDATE events SET status = 'closed', closed_at = $1, updated_at = $1, current_pct_bad = 0
            WHERE status <> 'closed'
            RETURNING id, kind, status, severity, region, opened_at, confirmed_at, updated_at, closed_at,
                      peak_pct_bad, current_pct_bad, max_affected, affected_aircraft, cells, merged_into,
                      ST_X(centroid) AS lon, ST_Y(centroid) AS lat
            """,
            ts(now),
        )
        for r in rows:
            event = dict(r)
            for k in ("opened_at", "confirmed_at", "updated_at", "closed_at"):
                event[k] = event[k].timestamp() if event[k] else None
            lon, lat = event.pop("lon"), event.pop("lat")
            event["centroid"] = [lon, lat] if lat is not None else None
            await conn.execute(
                "INSERT INTO outbox (topic, payload) VALUES ($1, $2)",
                "event.closed",
                {"change": "closed", "event": event, "at": now},
            )
    return len(rows)


async def record_event_changes(conn: asyncpg.Connection, now: float, changes: list[EventChange]) -> None:
    """Persist event state, a snapshot, and an outbox row atomically per change."""
    for ch in changes:
        e = ch.event
        payload = event_payload(e)
        geo = footprint_geojson(e.cells)
        lon, lat = payload["centroid"] or (None, None)
        async with conn.transaction():
            await conn.execute(
                UPSERT_EVENT,
                e.id,
                str(e.kind),
                str(e.status),
                e.region,
                ts(e.opened_at),
                ts(e.confirmed_at),
                ts(e.updated_at),
                ts(e.closed_at),
                e.peak_pct_bad,
                e.current_pct_bad,
                e.max_affected,
                len(e.affected_aircraft),
                str(e.severity),
                sorted(e.cells),
                geo,
                lon,
                lat,
                e.merged_into,
            )
            await conn.execute(
                """
                INSERT INTO event_snapshots (event_id, time, cells, affected, pct_bad, footprint)
                VALUES ($1, $2, $3, $4, $5, ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON($6), 4326)))
                ON CONFLICT DO NOTHING
                """,
                e.id,
                ts(now),
                len(e.cells),
                len(e.affected_aircraft),
                e.current_pct_bad,
                geo,
            )
            await conn.execute(
                "INSERT INTO outbox (topic, payload) VALUES ($1, $2)",
                f"event.{ch.change}",
                {"change": str(ch.change), "event": payload, "at": now},
            )
