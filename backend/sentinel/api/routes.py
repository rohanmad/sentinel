from __future__ import annotations

import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Literal

import asyncpg
import h3
import httpx
import orjson
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from sentinel.api.cache import cached_json, json_response
from sentinel.api.deps import current_user, get_app_settings, get_pool, get_redis, hash_key
from sentinel.api.live import in_bbox
from sentinel.api.schemas import AccountCreate, AlertRuleCreate, AreaCreate
from sentinel.api.targets import TargetError, validate_target
from sentinel.config import Settings
from sentinel.services.processor import LIVE_STATS_KEY
from sentinel.sources.regions import load_regions

router = APIRouter(prefix="/api")

# Seconds. Events change at most once per processor tick (30 s); stats and timeline move more slowly.
EVENTS_TTL = 5
STATS_TTL = 15
TIMELINE_TTL = 60

EVENT_COLUMNS = """
    id, kind, status, severity, region, opened_at, confirmed_at, updated_at, closed_at,
    round(peak_pct_bad::numeric, 2)::float8 AS peak_pct_bad,
    round(current_pct_bad::numeric, 2)::float8 AS current_pct_bad, max_affected, affected_aircraft, cells, merged_into,
    ST_AsGeoJSON(footprint)::json AS footprint, ST_X(centroid) AS lon, ST_Y(centroid) AS lat
"""


def parse_bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    if not bbox:
        return None
    try:
        w, s, e, n = (float(x) for x in bbox.split(","))
    except ValueError as exc:
        raise HTTPException(422, "bbox must be west,south,east,north") from exc
    if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= n <= 90):
        raise HTTPException(422, "bbox out of range")
    return w, s, e, n


def event_dict(row: asyncpg.Record) -> dict:
    d = dict(row)
    for k in ("opened_at", "confirmed_at", "updated_at", "closed_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    d["centroid"] = [d.pop("lon"), d.pop("lat")]
    return d


@router.get("/health")
async def health(pool: asyncpg.Pool = Depends(get_pool), redis: aioredis.Redis = Depends(get_redis)):
    await pool.fetchval("SELECT 1")
    await redis.ping()
    stats = await redis.get(LIVE_STATS_KEY)
    last_tick = orjson.loads(stats)["at"] if stats else None
    return {
        "status": "ok",
        "last_tick_age_s": round(time.time() - last_tick, 1) if last_tick else None,
    }


@router.get("/stats")
async def stats(pool: asyncpg.Pool = Depends(get_pool), redis: aioredis.Redis = Depends(get_redis)):
    return await cached_json(redis, "cache:stats", STATS_TTL, lambda: query_stats(pool, redis))


async def query_stats(pool: asyncpg.Pool, redis: aioredis.Redis) -> dict:
    live = await redis.get(LIVE_STATS_KEY)
    row = await pool.fetchrow(
        """
        SELECT
          (SELECT count(*) FROM events WHERE status <> 'pending') AS events_total,
          (SELECT count(*) FROM events WHERE status = 'active') AS events_active,
          (SELECT count(*) FROM events WHERE confirmed_at > now() - interval '24 hours') AS events_24h,
          (SELECT approximate_row_count('positions')) AS positions_total,
          (SELECT count(DISTINCT hex) FROM positions WHERE time > now() - interval '1 hour') AS aircraft_1h,
          (SELECT count(*) FROM positions WHERE time > now() - interval '5 minutes') AS positions_5m,
          (SELECT min(time) FROM positions) AS collecting_since
        """
    )
    d = dict(row)
    d["observations_per_second"] = round(d.pop("positions_5m") / 300, 1)
    d["collecting_since"] = d["collecting_since"].isoformat() if d["collecting_since"] else None
    return {"live": orjson.loads(live) if live else None, **d}


@router.get("/regions")
async def regions(settings: Settings = Depends(get_app_settings)):
    return [
        {"name": r.name, "lat": r.lat, "lon": r.lon, "radius_nm": r.radius_nm}
        for r in load_regions(settings.regions)
    ]


@router.get("/cells")
async def cells(
    request: Request,
    bbox: str | None = None,
    at: datetime | None = Query(default=None, description="ISO time for historical cells; omit for live"),
    pool: asyncpg.Pool = Depends(get_pool),
):
    box = parse_bbox(bbox)
    if at is None:
        snapshot = await request.app.state.hub.latest()
        items, snapshot_at = snapshot["cells"], snapshot["at"]
    else:
        rows = await pool.fetch(
            """
            WITH t AS (
                SELECT max(time) AS time FROM cell_stats
                WHERE time <= $1 AND time > $1 - interval '5 minutes'
            )
            SELECT cell, total, bad, round(pct_bad::numeric, 2)::float8 AS pct_bad, spoofed
            FROM cell_stats, t WHERE cell_stats.time = t.time
            """,
            at,
        )
        items = [dict(r) for r in rows]
        snapshot_at = await pool.fetchval(
            "SELECT extract(epoch FROM max(time)) FROM cell_stats WHERE time <= $1 AND time > $1 - interval '5 minutes'",
            at,
        )
    if box:
        items = [c for c in items if in_bbox(c["cell"], box)]
    return json_response(orjson.dumps({"at": snapshot_at, "count": len(items), "cells": items}))


@router.get("/events")
async def list_events(
    status: Literal["active", "closed", "all"] = "all",
    kind: Literal["jamming", "spoofing"] | None = None,
    region: str | None = None,
    since: datetime | None = None,
    bbox: str | None = None,
    limit: int = Query(default=50, le=500),
    pool: asyncpg.Pool = Depends(get_pool),
    redis: aioredis.Redis = Depends(get_redis),
):
    box = parse_bbox(bbox)
    key = f"cache:events:{status}:{kind}:{region}:{since and since.isoformat()}:{box}:{limit}"
    return await cached_json(
        redis, key, EVENTS_TTL, lambda: query_events(pool, status, kind, region, since, box, limit)
    )


async def query_events(pool, status, kind, region, since, box, limit) -> list[dict]:
    clauses = ["status <> 'pending'", "merged_into IS NULL"]
    args: list = []
    if status != "all":
        args.append(status)
        clauses.append(f"status = ${len(args)}")
    if kind:
        args.append(kind)
        clauses.append(f"kind = ${len(args)}")
    if region:
        args.append(region)
        clauses.append(f"region = ${len(args)}")
    if since:
        args.append(since)
        clauses.append(f"coalesce(closed_at, now()) >= ${len(args)}")
    if box:
        args.extend(box)
        n = len(args)
        clauses.append(f"footprint && ST_MakeEnvelope(${n - 3}, ${n - 2}, ${n - 1}, ${n}, 4326)")
    args.append(limit)
    rows = await pool.fetch(
        f"SELECT {EVENT_COLUMNS} FROM events WHERE {' AND '.join(clauses)} "
        f"ORDER BY confirmed_at DESC NULLS LAST LIMIT ${len(args)}",
        *args,
    )
    return [event_dict(r) for r in rows]


@router.get("/events/{event_id}")
async def get_event(
    event_id: str, pool: asyncpg.Pool = Depends(get_pool), redis: aioredis.Redis = Depends(get_redis)
):
    return await cached_json(
        redis, f"cache:event:{event_id}", EVENTS_TTL, lambda: query_event(pool, event_id)
    )


async def query_event(pool: asyncpg.Pool, event_id: str) -> dict:
    row = await pool.fetchrow(f"SELECT {EVENT_COLUMNS} FROM events WHERE id = $1", event_id)
    if row is None or row["status"] == "pending":
        raise HTTPException(404, "event not found")
    snaps = await pool.fetch(
        "SELECT time, cells, affected, round(pct_bad::numeric, 2)::float8 AS pct_bad "
        "FROM event_snapshots WHERE event_id = $1 ORDER BY time",
        event_id,
    )
    d = event_dict(row)
    d["timeline"] = [
        {
            "time": s["time"].isoformat(),
            "cells": s["cells"],
            "affected": s["affected"],
            "pct_bad": s["pct_bad"],
        }
        for s in snaps
    ]
    return d


async def event_zone(pool: asyncpg.Pool, event_id: str):
    """The event's H3 cells, a padded lon/lat box around them, and the window it was active in."""
    row = await pool.fetchrow(
        "SELECT cells, opened_at, closed_at FROM events WHERE id = $1 AND status <> 'pending'", event_id
    )
    if row is None:
        raise HTTPException(404, "event not found")
    cells = set(row["cells"])
    res = h3.get_resolution(next(iter(cells))) if cells else 4
    centers = [h3.cell_to_latlng(c) for c in cells] or [(0.0, 0.0)]
    lats, lons = [p[0] for p in centers], [p[1] for p in centers]
    pad = 0.5  # degrees; cell membership is checked exactly afterwards
    box = (min(lons) - pad, min(lats) - pad, max(lons) + pad, max(lats) + pad)
    start = row["opened_at"] - timedelta(minutes=1)
    end = (row["closed_at"] or datetime.now(UTC)) + timedelta(minutes=1)
    return cells, res, box, start, end


@router.get("/events/{event_id}/aircraft")
async def event_aircraft(event_id: str, pool: asyncpg.Pool = Depends(get_pool)):
    """Aircraft seen inside the event's zones while it was active, most-degraded first."""
    cells, res, box, start, end = await event_zone(pool, event_id)
    # Aircraft count if any of their reports fell inside the zone, not only their latest one.
    reports = await pool.fetch(
        """
        SELECT hex, time, lat, lon, vote FROM positions
        WHERE time BETWEEN $1 AND $2 AND lon BETWEEN $3 AND $4 AND lat BETWEEN $5 AND $6
        """,
        start,
        end,
        box[0],
        box[2],
        box[1],
        box[3],
    )
    seen: dict[str, dict] = {}
    for r in reports:
        if h3.latlng_to_cell(r["lat"], r["lon"], res) not in cells:
            continue
        s = seen.setdefault(
            r["hex"], {"reports": 0, "degraded_reports": 0, "first_degraded": None, "last_seen": None}
        )
        s["reports"] += 1
        s["last_seen"] = max(filter(None, [s["last_seen"], r["time"]]))
        if r["vote"] == 2:
            s["degraded_reports"] += 1
            s["first_degraded"] = min(filter(None, [s["first_degraded"], r["time"]]))
    if not seen:
        return []
    latest = await pool.fetch(
        """
        SELECT DISTINCT ON (hex) hex, flight, alt_baro, nic, nac_p, pos_type, lat, lon
        FROM positions WHERE hex = ANY($1) AND time BETWEEN $2 AND $3
        ORDER BY hex, time DESC
        """,
        list(seen),
        start,
        end,
    )
    out = []
    for r in latest:
        d = {**dict(r), **seen[r["hex"]]}
        for k in ("last_seen", "first_degraded"):
            if d[k] is not None:
                d[k] = d[k].isoformat()
        out.append(d)
    out.sort(key=lambda d: (-d["degraded_reports"], -datetime.fromisoformat(d["last_seen"]).timestamp()))
    return out[:200]


@router.get("/events/{event_id}/spoofs")
async def event_spoofs(event_id: str, pool: asyncpg.Pool = Depends(get_pool)):
    """Position jumps inside the event's zones: the fake (reported) and true positions for each."""
    cells, res, box, start, end = await event_zone(pool, event_id)
    rows = await pool.fetch(
        """
        SELECT time, hex, from_lat, from_lon, to_lat, to_lon, implied_speed_kt, jump_nm
        FROM spoof_reports
        WHERE time BETWEEN $1 AND $2
          AND ((from_lon BETWEEN $3 AND $4 AND from_lat BETWEEN $5 AND $6)
            OR (to_lon BETWEEN $3 AND $4 AND to_lat BETWEEN $5 AND $6))
        ORDER BY time DESC
        LIMIT 500
        """,
        start,
        end,
        box[0],
        box[2],
        box[1],
        box[3],
    )
    out = []
    for r in rows:
        in_zone = any(
            h3.latlng_to_cell(lat, lon, res) in cells
            for lat, lon in ((r["from_lat"], r["from_lon"]), (r["to_lat"], r["to_lon"]))
        )
        if in_zone:
            d = dict(r)
            d["time"] = d["time"].isoformat()
            out.append(d)
    return out[:200]


@router.get("/timeline")
async def timeline(
    hours: int = Query(default=24, ge=1, le=24 * 14),
    bucket_minutes: int = Query(default=30, ge=5, le=1440),
    pool: asyncpg.Pool = Depends(get_pool),
    redis: aioredis.Redis = Depends(get_redis),
):
    """Degraded-aircraft share over time across all monitored regions."""
    return await cached_json(
        redis,
        f"cache:timeline:{hours}:{bucket_minutes}",
        TIMELINE_TTL,
        lambda: query_timeline(pool, hours, bucket_minutes),
    )


async def query_timeline(pool: asyncpg.Pool, hours: int, bucket_minutes: int) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT time_bucket(make_interval(mins => $2), time) AS bucket,
               avg(bad)::float AS avg_bad, avg(total)::float AS avg_total,
               count(DISTINCT cell) FILTER (WHERE pct_bad >= 10 AND total >= 3) AS hot_cells
        FROM cell_stats
        WHERE time > now() - make_interval(hours => $1)
        GROUP BY 1 ORDER BY 1
        """,
        hours,
        bucket_minutes,
    )
    return [
        {
            "time": r["bucket"].isoformat(),
            "hot_cells": r["hot_cells"],
            "avg_bad": round(r["avg_bad"], 3),
            "avg_total": round(r["avg_total"], 2),
        }
        for r in rows
    ]


@router.get("/aircraft/{hex_id}/track")
async def aircraft_track(
    hex_id: str, minutes: int = Query(default=120, ge=1, le=24 * 60), pool: asyncpg.Pool = Depends(get_pool)
):
    rows = await pool.fetch(
        """
        SELECT time, lat, lon, alt_baro, nic, nac_p, pos_type, vote, flight
        FROM positions WHERE hex = $1 AND time > now() - make_interval(mins => $2)
        ORDER BY time
        """,
        hex_id.lower(),
        minutes,
    )
    return [{**dict(r), "time": r["time"].isoformat()} for r in rows]


# --- accounts, areas, alert rules -------------------------------------------------------------


@router.post("/accounts", status_code=201)
async def create_account(body: AccountCreate, pool: asyncpg.Pool = Depends(get_pool)):
    api_key = "snt_" + secrets.token_urlsafe(24)
    try:
        user = await pool.fetchrow(
            "INSERT INTO users (email, api_key_hash) VALUES ($1, $2) RETURNING id, email, created_at",
            body.email.lower(),
            hash_key(api_key),
        )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(409, "an account with this email already exists") from exc
    return {
        "id": user["id"],
        "email": user["email"],
        "api_key": api_key,
        "note": "Store this key now; it cannot be shown again.",
    }


@router.get("/me")
async def me(user=Depends(current_user)):
    return {"id": user["id"], "email": user["email"], "created_at": user["created_at"].isoformat()}


@router.post("/areas", status_code=201)
async def create_area(body: AreaCreate, user=Depends(current_user), pool: asyncpg.Pool = Depends(get_pool)):
    if body.geometry:
        geom_sql, args = "ST_SetSRID(ST_GeomFromGeoJSON($3), 4326)", [orjson.dumps(body.geometry).decode()]
    else:
        geom_sql = "ST_Buffer(ST_SetSRID(ST_MakePoint($3, $4), 4326)::geography, $5)::geometry"
        args = [body.center[0], body.center[1], body.radius_nm * 1852]
    try:
        row = await pool.fetchrow(
            f"""
            WITH g AS (SELECT {geom_sql} AS geom)
            INSERT INTO areas (user_id, name, geom)
            SELECT $1, $2, geom FROM g WHERE ST_IsValid(geom)
            RETURNING id, name, ST_AsGeoJSON(geom)::json AS geometry, ST_Area(geom::geography) / 1e6 AS area_km2
            """,
            user["id"],
            body.name,
            *args,
        )
    except asyncpg.PostgresError as exc:
        raise HTTPException(422, f"invalid geometry: {exc}") from exc
    if row is None:
        raise HTTPException(422, "invalid geometry")
    return dict(row)


@router.get("/areas")
async def list_areas(user=Depends(current_user), pool: asyncpg.Pool = Depends(get_pool)):
    rows = await pool.fetch(
        "SELECT id, name, ST_AsGeoJSON(geom)::json AS geometry FROM areas WHERE user_id = $1 ORDER BY id",
        user["id"],
    )
    return [dict(r) for r in rows]


@router.delete("/areas/{area_id}", status_code=204)
async def delete_area(area_id: int, user=Depends(current_user), pool: asyncpg.Pool = Depends(get_pool)):
    status = await pool.execute("DELETE FROM areas WHERE id = $1 AND user_id = $2", area_id, user["id"])
    if status.endswith("0"):
        raise HTTPException(404, "area not found")


@router.post("/alert-rules", status_code=201)
async def create_rule(
    body: AlertRuleCreate,
    user=Depends(current_user),
    pool: asyncpg.Pool = Depends(get_pool),
    settings: Settings = Depends(get_app_settings),
):
    try:
        await validate_target(body.channel, body.target, settings.allow_private_webhooks)
    except TargetError as exc:
        raise HTTPException(422, str(exc)) from exc
    owned = await pool.fetchval(
        "SELECT 1 FROM areas WHERE id = $1 AND user_id = $2", body.area_id, user["id"]
    )
    if not owned:
        raise HTTPException(404, "area not found")
    row = await pool.fetchrow(
        """
        INSERT INTO alert_rules (user_id, area_id, kinds, min_severity, channel, target)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id, area_id, kinds, min_severity, channel, enabled, created_at
        """,
        user["id"],
        body.area_id,
        body.kinds,
        body.min_severity,
        body.channel,
        body.target,
    )
    return {**dict(row), "created_at": row["created_at"].isoformat()}


@router.get("/alert-rules")
async def list_rules(user=Depends(current_user), pool: asyncpg.Pool = Depends(get_pool)):
    rows = await pool.fetch(
        "SELECT id, area_id, kinds, min_severity, channel, enabled FROM alert_rules WHERE user_id = $1 ORDER BY id",
        user["id"],
    )
    return [dict(r) for r in rows]


@router.delete("/alert-rules/{rule_id}", status_code=204)
async def delete_rule(rule_id: int, user=Depends(current_user), pool: asyncpg.Pool = Depends(get_pool)):
    status = await pool.execute("DELETE FROM alert_rules WHERE id = $1 AND user_id = $2", rule_id, user["id"])
    if status.endswith("0"):
        raise HTTPException(404, "rule not found")


@router.post("/alert-rules/{rule_id}/test")
async def test_rule(
    rule_id: int,
    request: Request,
    user=Depends(current_user),
    pool: asyncpg.Pool = Depends(get_pool),
    settings: Settings = Depends(get_app_settings),
):
    rule = await pool.fetchrow(
        "SELECT channel, target FROM alert_rules WHERE id = $1 AND user_id = $2", rule_id, user["id"]
    )
    if rule is None:
        raise HTTPException(404, "rule not found")
    text = "[Sentinel] Test alert: this rule is connected."
    body = {"content": text} if rule["channel"] == "discord" else {"text": text, "change": "test"}
    try:
        await validate_target(rule["channel"], rule["target"], settings.allow_private_webhooks)
        resp = await request.app.state.http.post(rule["target"], json=body)
        resp.raise_for_status()
    except (httpx.HTTPError, TargetError) as exc:
        raise HTTPException(502, f"delivery failed: {exc}") from exc
    return {"delivered": True}


@router.get("/notifications")
async def list_notifications(
    user=Depends(current_user), pool: asyncpg.Pool = Depends(get_pool), days: int = Query(default=7, le=90)
):
    rows = await pool.fetch(
        """
        SELECT n.id, n.rule_id, n.event_id, n.change, n.status, n.attempts, n.created_at, n.sent_at, n.last_error
        FROM notifications n JOIN alert_rules r ON r.id = n.rule_id
        WHERE r.user_id = $1 AND n.created_at > $2 ORDER BY n.id DESC LIMIT 200
        """,
        user["id"],
        datetime.now(UTC) - timedelta(days=days),
    )
    return [
        {
            **dict(r),
            "created_at": r["created_at"].isoformat(),
            "sent_at": r["sent_at"].isoformat() if r["sent_at"] else None,
        }
        for r in rows
    ]
