from __future__ import annotations

import time
from datetime import UTC, datetime

import httpx
import pytest

from sentinel.api.app import create_app
from sentinel.api.targets import TargetError, validate_target

from .helpers import make_event, record


@pytest.fixture
async def client(settings, pool, redis_client):
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def signup(client: httpx.AsyncClient, email: str = "pilot@example.com") -> dict[str, str]:
    r = await client.post("/api/accounts", json={"email": email})
    assert r.status_code == 201, r.text
    return {"X-API-Key": r.json()["api_key"]}


async def test_health(client):
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


async def test_accounts_and_auth(client):
    key = await signup(client)
    assert key["X-API-Key"].startswith("snt_")
    assert (await client.post("/api/accounts", json={"email": "PILOT@example.com"})).status_code == 409
    assert (await client.get("/api/me")).status_code == 401
    assert (await client.get("/api/me", headers={"X-API-Key": "snt_wrong"})).status_code == 401
    me = await client.get("/api/me", headers=key)
    assert me.json()["email"] == "pilot@example.com"


async def test_area_validation(client):
    key = await signup(client)
    both = {
        "name": "x",
        "center": [20, 55],
        "radius_nm": 50,
        "geometry": {"type": "Point", "coordinates": [0, 0]},
    }
    assert (await client.post("/api/areas", json=both, headers=key)).status_code == 422
    neither = {"name": "x"}
    assert (await client.post("/api/areas", json=neither, headers=key)).status_code == 422
    circle = await client.post(
        "/api/areas", json={"name": "Gdansk", "center": [18.6, 54.4], "radius_nm": 100}, headers=key
    )
    assert circle.status_code == 201
    assert 100_000 < circle.json()["area_km2"] < 120_000  # pi * (185.2 km)^2 ~= 107,750 km^2


async def test_users_cannot_touch_each_others_resources(client):
    alice = await signup(client, "alice@example.com")
    bob = await signup(client, "bob@example.com")
    area = (
        await client.post("/api/areas", json={"name": "a", "center": [0, 0], "radius_nm": 10}, headers=alice)
    ).json()
    rule = {"area_id": area["id"], "channel": "webhook", "target": "http://hooks.test/a"}
    assert (await client.post("/api/alert-rules", json=rule, headers=bob)).status_code == 404
    assert (await client.delete(f"/api/areas/{area['id']}", headers=bob)).status_code == 404
    assert (await client.get("/api/areas", headers=bob)).json() == []
    assert (await client.post("/api/alert-rules", json=rule, headers=alice)).status_code == 201


async def test_events_listing_detail_and_bbox(client, pool):
    await record(pool, make_event("evt_baltic", 54.7, 20.5, pct_bad=33.333))
    await record(pool, make_event("evt_gulf", 26.5, 52.0, pct_bad=12.0))

    events = (await client.get("/api/events", params={"status": "active"})).json()
    assert {e["id"] for e in events} == {"evt_baltic", "evt_gulf"}
    baltic = next(e for e in events if e["id"] == "evt_baltic")
    assert baltic["peak_pct_bad"] == 33.33
    assert baltic["footprint"]["type"] == "MultiPolygon"

    europe = (await client.get("/api/events", params={"bbox": "10,45,30,60"})).json()
    assert [e["id"] for e in europe] == ["evt_baltic"]

    detail = (await client.get("/api/events/evt_baltic")).json()
    assert len(detail["timeline"]) == 1
    assert detail["cells"]
    assert (await client.get("/api/events/nope")).status_code == 404
    assert (await client.get("/api/events", params={"bbox": "1,2,3"})).status_code == 422


async def test_event_aircraft_and_spoofs_are_scoped_to_the_zone(client, pool):
    await record(pool, make_event("evt_z", 54.7, 20.5, pct_bad=33.3))
    now = time.time()
    # (hex, lat, lon, vote): two aircraft inside the zone, one far away.
    positions = [
        ("3c0001", 54.7, 20.5, 2),
        ("3c0002", 54.7, 20.6, 1),
        ("3c0003", 26.5, 52.0, 2),
    ]
    spoofs = [
        ("3c0001", 54.7, 20.5, 54.8, 20.6),  # inside the zone
        ("3c0009", 26.5, 52.0, 26.6, 52.1),  # far away
    ]
    async with pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO positions (time, hex, lat, lon, on_ground, pos_type, source, vote, nic) "
            "VALUES ($1, $2, $3, $4, false, 'adsb_icao', 'adsb.fi', $5, 8)",
            [(datetime.fromtimestamp(now - 60, UTC), h, la, lo, v) for h, la, lo, v in positions],
        )
        await conn.executemany(
            "INSERT INTO spoof_reports (time, hex, from_lat, from_lon, to_lat, to_lon, implied_speed_kt, jump_nm) "
            "VALUES ($1, $2, $3, $4, $5, $6, 1500, 40)",
            [(datetime.fromtimestamp(now - 60, UTC), h, *rest) for h, *rest in spoofs],
        )

    aircraft = (await client.get("/api/events/evt_z/aircraft")).json()
    assert [a["hex"] for a in aircraft] == ["3c0001", "3c0002"]  # most degraded first
    assert aircraft[0]["degraded_reports"] == 1 and aircraft[1]["degraded_reports"] == 0

    jumps = (await client.get("/api/events/evt_z/spoofs")).json()
    assert [j["hex"] for j in jumps] == ["3c0001"]
    assert (await client.get("/api/events/nope/aircraft")).status_code == 404
    assert (await client.get("/api/events/nope/spoofs")).status_code == 404


async def test_rate_limit(settings, pool, redis_client):
    app = create_app(settings.model_copy(update={"api_rate_limit_per_minute": 3}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            headers = {"X-Real-IP": "203.0.113.7"}
            codes = [(await c.get("/api/regions", headers=headers)).status_code for _ in range(4)]
            assert codes == [200, 200, 200, 429]
            other = await c.get("/api/regions", headers={"X-Real-IP": "203.0.113.8"})
            assert other.status_code == 200
            assert (await c.get("/api/health", headers=headers)).status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/hook",
        "https://127.0.0.1/hook",
        "https://10.0.0.5/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/hook",
        "https:///nohost",
    ],
)
async def test_webhook_targets_reject_private_addresses(url):
    with pytest.raises(TargetError):
        await validate_target("webhook", url, allow_private=False)


async def test_discord_targets_must_be_webhooks():
    with pytest.raises(TargetError):
        await validate_target("discord", "https://example.com/api/webhooks/1/x", allow_private=True)
    with pytest.raises(TargetError):
        await validate_target("discord", "https://discord.com/channels/1", allow_private=True)
