# Sentinel

[![CI](https://github.com/rohanmad/sentinel/actions/workflows/ci.yml/badge.svg)](https://github.com/rohanmad/sentinel/actions/workflows/ci.yml)

Real-time GPS jamming and spoofing detection from public aircraft transponder (ADS-B) data.

![Live map](docs/live-map.png)

Each event has its own page with the zones it covers, the aircraft that reported degraded GPS (with flight paths), and any position jumps:

![Event page](docs/event-page.png)

Aircraft continuously broadcast their position along with how much they trust it (the NIC and NACp integrity fields). When GPS is jammed those values collapse; when it is spoofed, positions jump impossibly far. Sentinel ingests live traffic from community receiver networks, finds places where many aircraft are affected at once, and tracks each one as an event with a footprint, a timeline, and alerts for anyone watching that area.

In its first hour running, it independently flagged the interference zones that pilots and aviation agencies report most often: Kaliningrad and northern Poland, the Gulf of Finland, Gotland, the western Black Sea, Syria, and the Persian Gulf (including spoofing near the UAE). The US control regions stayed quiet.

## Features

- **Live map** of H3 hexagons colored by the share of aircraft with degraded navigation, plus outlines for suspected spoofing, pushed over WebSocket and filtered to each client's viewport.
- **Event tracking** with hysteresis, merging of neighboring cells, and per-event pages showing the footprint and how severity changed over time.
- **Alerts**: users watch an area (a circle or GeoJSON polygon) and get Discord or webhook notifications when an event opens, escalates, or ends inside it.
- **REST API** with API keys, per-key and per-IP rate limits, and OpenAPI docs at `/api/docs`.
- **Backtest harness** that replays traffic through the production detector on a simulated clock and scores it against ground truth. CI fails if detection quality regresses.
- **Observability**: Prometheus metrics from every service and a provisioned Grafana dashboard.

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    A[adsb.fi open data]
    B[adsb.lol]
  end
  A & B --> P[Poller<br/>per-source rate limits,<br/>backoff on 429]
  P -- XADD raw.adsb --> R[(Redis Streams)]
  R -- consumer group --> X[Processor<br/>tracker, H3 aggregator,<br/>event detector]
  X -- COPY positions,<br/>cell stats --> D[(TimescaleDB + PostGIS)]
  X -- events + outbox<br/>in one transaction --> D
  X -- live snapshot<br/>pub/sub --> API
  D --> N[Notifier<br/>outbox fan-out,<br/>leases, retries]
  N --> W[Discord / webhooks]
  D --> API[FastAPI<br/>REST + WebSocket]
  API --> UI[React + MapLibre + deck.gl]
```

| Service | Role |
| --- | --- |
| `poller` | Polls each monitored region from each source, sharing a token bucket per source, and appends raw responses to a Redis stream. |
| `processor` | Reads the stream in a consumer group, classifies every position, aggregates votes into H3 cells over a 30-minute window, updates events every 30 s, writes to TimescaleDB, and publishes a live snapshot. Its state is checkpointed to Redis (versioned) so a restart resumes without losing the window; if a checkpoint can't be restored, events left open are closed and their subscribers notified before detection starts fresh. |
| `notifier` | Turns outbox rows into per-rule notifications (idempotency keys make retries harmless), leases due rows with `FOR UPDATE SKIP LOCKED`, and retries with jittered exponential backoff. Webhook targets are re-checked against private address ranges at send time. |
| `api` | FastAPI with asyncpg. Serves live cells from the in-memory snapshot, caches database-backed reads in Redis with per-process request coalescing, and fans WebSocket frames out with one-slot queues so slow clients skip stale frames instead of building a backlog. |
| `web` | Vite + React + TypeScript, MapLibre basemap with a deck.gl H3 layer, served by nginx. Route-level code splitting keeps the initial load at 83 kB gzipped. |

Storage uses TimescaleDB hypertables with compression and retention policies, a continuous aggregate for daily cell statistics, and PostGIS for event footprints and alert areas (`ST_Intersects` decides who gets notified).

## Detection method

The approach follows [GPSJAM](https://gpsjam.org/faq) and published research on ADS-B-based interference monitoring, with additions to suppress false alarms:

1. **Only trustworthy witnesses vote.** MLAT and TIS-B positions are computed on the ground and always report NIC 0, so they are ignored unless the feed marks the aircraft's GPS as lost. An aircraft only counts after reporting good integrity (NIC ≥ 7, NACp ≥ 8) earlier in the same flight, which filters out old or faulty avionics.
2. **Onset, not recovery.** Degraded reports count for 20 minutes after GPS degrades, so slow recovery after leaving a jammed area doesn't paint cells far away.
3. **One aircraft, one vote per cell.** H3 resolution 4 (~1,800 km²), 30-minute sliding window, share = `100 × max(0, bad − 1) / total`, at least 3 aircraft per cell and 2 degraded ones to open.
4. **Events with hysteresis.** Open at 10%, keep cells above 5%, confirm after two consecutive ticks, close after 10 quiet minutes. Connected cells (within 2 rings) form one event, and a new event within 150 nm of an active one joins it, so one jammer produces one event rather than a dozen.
5. **Spoofing is separate.** Jumps over 1,200 kt and 5 nm are flagged. A per-aircraft toggle tracks whether the aircraft is currently spoofed, so the jump back to its true track is credited to the real location instead of the fake one.

## Results

**Live detections.** These events opened within the first hour of collection on Dec 1, 2026. They match publicly reported interference hotspots, and no events opened in the US control regions.

| Monitored region | Where the affected cells were | Kind | Peak degraded | Aircraft |
| --- | --- | --- | --- | --- |
| Southern Baltic / Kaliningrad | Northern and central Poland | jamming | 91.7% | 28 |
| Gulf of Finland | Southern Finland | jamming | 92.3% | 7 |
| Central Baltic / Gotland | Off southern Sweden | jamming | 88.9% | 9 |
| Black Sea West | Romanian / Bulgarian coast | jamming | 80.0% | 12 |
| Persian Gulf | Off Bahrain and Saudi Arabia | jamming | 45.5% | 23 |
| Persian Gulf | UAE coast | jamming | 31.7% | 26 |
| Persian Gulf | UAE coast | spoofing | 45.5% | 14 |
| Levant | Central Syria (closed after 43 min) | jamming | 44.4% | 3 |

**Synthetic backtest** (`sentinel backtest synthetic --seeds 20 --hours 4`): 20 scenarios, 80 simulated hours, 1.9M positions from simulated flights crossing randomly placed jammers and spoofers.

| Metric | Value |
| --- | --- |
| Emitters detected | 37 / 37 |
| False alarms | 0 |
| Detection delay | median 56 s, p95 137 s |
| Replay throughput | ~135,000 positions/s on one core |

Synthetic traffic checks the pipeline against a known answer; it isn't a measure of real-world accuracy. The same harness can replay recorded positions (`sentinel backtest archive`) against reported events.

**Load test** (`loadtest/k6.js`, everything on one 8-core laptop: database, pipeline, API, and load generator). The traffic mix is 45% viewport cell queries, 25% event lists, 15% event pages, and 15% stats/timeline, with 200 WebSocket clients connected throughout.

| Offered load | Requests | Errors | p50 | p95 |
| --- | --- | --- | --- | --- |
| 500 req/s peak | 58,500 | 0 | 1.2 ms | 3.5 ms |
| 1,000 req/s peak | 114,207 | 0 | 1.2 ms | 54 ms |
| 2,000 req/s peak (overload) | 189,370 | 0 | 34 ms | 2.1 s |

Past saturation (about 1,600 req/s served on this machine), requests queue for a bounded Redis connection pool instead of failing, so latency rises but nothing errors. Before response caching and in-memory snapshots, p95 at 500 req/s was 1.02 s.

**Pipeline** (Prometheus, live): about 1,600 aircraft tracked across 12 regions, 30–40 positions/s ingested, every upstream poll successful (683 of 683 over 30 minutes), processor ticks p50 82 ms. A position is on the live map a median of 16 s after the aircraft broadcast it (p95 39 s), most of which is the 30 s poll interval.

![Grafana](docs/grafana.png)

## Running it

Requirements: Docker with Compose.

```bash
git clone https://github.com/rohanmad/sentinel && cd sentinel
cp .env.example .env
docker compose up -d --build            # db, redis, migrate, api, poller, processor, notifier, web
open http://localhost:8080
```

Cells appear after the first processor tick (~30 s); events need a few minutes of history.

```bash
docker compose --profile observability up -d   # Prometheus :9090, Grafana :3000
docker compose --profile loadtest run --rm k6  # PEAK_RPS=1000 for a heavier run
```

Local development:

```bash
cd backend && uv sync
uv run pytest                     # 44 tests; integration tests use the compose db (port 5433) and redis
uv run sentinel backtest synthetic --seeds 10 --hours 4
cd ../frontend && npm install && npm run dev   # proxies /api and /ws to localhost:8000
```

## API

Interactive docs: `http://localhost:8080/api/docs`.

| Endpoint | Description |
| --- | --- |
| `GET /api/cells?bbox=w,s,e,n[&at=ISO]` | Live (or historical) cell statistics |
| `GET /api/events?status=&kind=&bbox=&since=` | Events, filterable by area and time |
| `GET /api/events/{id}` | Event detail with footprint and timeline |
| `GET /api/events/{id}/aircraft` | Aircraft seen in the event's zones while it was active, most degraded first |
| `GET /api/events/{id}/spoofs` | Position jumps inside the event's zones |
| `GET /api/timeline?hours=` | Interference over time |
| `GET /api/aircraft/{hex}/track` | One aircraft's recent positions and integrity |
| `WS /ws/live` | Live snapshots; send `{"bbox": [w,s,e,n]}` to filter |
| `POST /api/accounts` | Create an account and receive an API key |
| `POST /api/areas`, `POST /api/alert-rules`, `POST /api/alert-rules/{id}/test` | Watch areas and route alerts (requires `X-API-Key`) |

## Project layout

```
backend/sentinel/
  detection/   tracker, H3 aggregator, event detector, geometry (pure, no I/O)
  sources/     readsb-format client and parser, region definitions
  services/    poller, processor, notifier
  storage/     asyncpg repository, Redis helpers
  api/         FastAPI app, routes, live WebSocket hub, response cache, webhook target validation
  backtest/    synthetic traffic generator, replay on a simulated clock, scoring
backend/migrations/   Alembic: hypertables, compression, retention, continuous aggregate
frontend/src/         React app (map, event pages, alerts)
ops/                  Prometheus config, Grafana provisioning and dashboard
loadtest/             k6 scenario
.github/workflows/    CI
```

## Testing and CI

- 23 unit tests for the detector, covering witness rules, onset windows, hysteresis, merging, and spoof attribution.
- 21 integration tests against real TimescaleDB and Redis: auth, ownership checks, area validation, bbox queries, rate limiting, SSRF rejection, zone-scoped event aircraft and position jumps, and the notifier's fan-out, idempotency, backoff, dead-lettering, send-time revalidation, and closing events orphaned by a lost checkpoint.
- CI runs ruff, the full test suite with TimescaleDB and Redis service containers, a synthetic backtest that fails the build if detection rate, false alarms, or delay regress, the frontend lint and build, and the Docker image builds.

## Limitations

- Low integrity means *suspected* interference, not a confirmed jammer. Avionics faults can look similar; the witness rules reduce this but can't eliminate it.
- No traffic means no data. Empty areas are unknown, not clean.
- The map shows where aircraft were affected, not where an emitter is.
- Coverage depends on volunteer receivers, which are dense in Europe and sparse over oceans and conflict zones.

## License

Code is MIT licensed (see [LICENSE](LICENSE)). Aircraft data remains under its providers' terms.

## Data and attribution

Aircraft data from [adsb.fi](https://adsb.fi) and [adsb.lol](https://adsb.lol) contributors, used under each service's terms (ODbL 1.0 for adsb.lol). Basemap © OpenStreetMap contributors, © CARTO. Sentinel polls conservatively (0.5 requests/s per source by default) and identifies itself with a descriptive User-Agent.
