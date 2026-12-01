import os

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
    start_http_server,
)

POLL_REQUESTS = Counter("sentinel_poll_requests_total", "Upstream poll requests", ["source", "status"])
POLL_LATENCY = Histogram("sentinel_poll_latency_seconds", "Upstream request latency", ["source"])
AIRCRAFT_PER_POLL = Histogram(
    "sentinel_aircraft_per_poll",
    "Aircraft per region response",
    buckets=(0, 10, 50, 100, 200, 400, 800, 1600),
)

OBS_INGESTED = Counter("sentinel_observations_total", "Observations accepted by the processor", ["vote"])
OBS_DUPLICATES = Counter("sentinel_observation_duplicates_total", "Duplicate or out-of-order observations")
POSITIONS_WRITTEN = Counter("sentinel_positions_written_total", "Rows copied into positions")
DATA_AGE = Histogram(
    "sentinel_observation_age_at_tick_seconds",
    "Age of an observation when its cell statistics are published (end-to-end pipeline latency)",
    buckets=(1, 2, 5, 10, 20, 30, 45, 60, 90, 120, 300),
)
TICK_DURATION = Histogram("sentinel_tick_duration_seconds", "Processor tick duration")
CELLS = Gauge("sentinel_cells", "Cells with traffic in the current window")
ACTIVE_EVENTS = Gauge("sentinel_active_events", "Active events", ["kind"])
EVENT_CHANGES = Counter("sentinel_event_changes_total", "Event lifecycle changes", ["kind", "change"])
TRACKED_AIRCRAFT = Gauge("sentinel_tracked_aircraft", "Aircraft with live state")
STREAM_LAG = Gauge("sentinel_stream_pending", "Unacknowledged messages in the raw stream")

NOTIFICATIONS = Counter(
    "sentinel_notifications_total", "Notification delivery attempts", ["channel", "result"]
)
NOTIFICATION_LATENCY = Histogram(
    "sentinel_notification_delay_seconds",
    "Event change to successful delivery",
    buckets=(0.5, 1, 2, 5, 10, 30, 60, 300),
)

WS_CLIENTS = Gauge("sentinel_ws_clients", "Connected WebSocket clients", multiprocess_mode="livesum")
WS_MESSAGES = Counter("sentinel_ws_messages_total", "Messages sent to WebSocket clients")
CACHE = Counter("sentinel_api_cache_total", "API response cache lookups", ["family", "result"])
HTTP_REQUESTS = Histogram(
    "sentinel_http_request_duration_seconds",
    "API request latency",
    ["method", "route", "status"],
    buckets=(0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)


def serve(port: int) -> None:
    if port:
        start_http_server(port)


def render() -> bytes:
    """Exposition for this process, or for all API workers when running under multiprocess mode."""
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return generate_latest(registry)
    return generate_latest()
