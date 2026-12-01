from __future__ import annotations

import statistics
import time
from collections.abc import Iterable
from dataclasses import dataclass, field

import h3

from sentinel.config import DetectionSettings
from sentinel.detection.events import Change
from sentinel.detection.geo import haversine_nm
from sentinel.detection.processor import Processor
from sentinel.models import EventKind, Observation
from sentinel.sources.regions import Region


@dataclass(slots=True)
class DetectedEvent:
    id: str
    kind: EventKind
    confirmed_at: float
    closed_at: float | None
    cells: set[str]
    peak_pct_bad: float
    max_affected: int


@dataclass(frozen=True, slots=True)
class GroundTruth:
    kind: EventKind
    lat: float
    lon: float
    radius_nm: float
    start: float
    end: float
    label: str = ""


@dataclass(slots=True)
class ReplayResult:
    events: list[DetectedEvent]
    observations: int
    ticks: int
    wall_seconds: float
    sim_seconds: float

    @property
    def throughput(self) -> float:
        return self.observations / self.wall_seconds if self.wall_seconds else 0.0

    @property
    def speedup(self) -> float:
        return self.sim_seconds / self.wall_seconds if self.wall_seconds else 0.0


def replay(
    observations: Iterable[Observation],
    settings: DetectionSettings,
    tick_seconds: float = 30.0,
    regions: tuple[Region, ...] = (),
    end: float | None = None,
) -> ReplayResult:
    """Feed observations through the production Processor on a simulated clock."""
    proc = Processor(settings, regions)
    detected: dict[str, DetectedEvent] = {}
    batch: list[Observation] = []
    n = ticks = 0
    next_tick: float | None = None
    first_ts = last_ts = None

    def run_tick(now: float) -> None:
        nonlocal ticks
        proc.ingest(batch)
        batch.clear()
        ticks += 1
        for ch in proc.tick(now).changes:
            e = ch.event
            if ch.change == Change.OPENED:
                detected[e.id] = DetectedEvent(
                    e.id, e.kind, e.confirmed_at, None, set(e.cells), e.peak_pct_bad, e.max_affected
                )
            elif e.id in detected:
                d = detected[e.id]
                d.cells |= e.cells
                d.peak_pct_bad = e.peak_pct_bad
                d.max_affected = e.max_affected
                if ch.change == Change.CLOSED:
                    d.closed_at = e.closed_at

    wall0 = time.perf_counter()
    for o in observations:
        if first_ts is None:
            first_ts = o.ts
            next_tick = o.ts + tick_seconds
        while o.ts >= next_tick:
            run_tick(next_tick)
            next_tick += tick_seconds
        batch.append(o)
        last_ts = o.ts
        n += 1
    if next_tick is not None:
        stop = max(end or last_ts, last_ts) + settings.close_grace_seconds + tick_seconds
        while next_tick <= stop:
            run_tick(next_tick)
            next_tick += tick_seconds
    wall = time.perf_counter() - wall0
    sim = (last_ts - first_ts) if first_ts is not None else 0.0
    return ReplayResult(list(detected.values()), n, ticks, wall, sim)


@dataclass(slots=True)
class Score:
    ground_truth: int
    detected: int
    true_positives: int
    false_alarms: int
    detection_rate: float
    false_alarms_per_day: float
    delays_s: list[float] = field(default_factory=list)
    matches: list[tuple[str, str]] = field(default_factory=list)

    @property
    def median_delay_s(self) -> float | None:
        return statistics.median(self.delays_s) if self.delays_s else None

    @property
    def p95_delay_s(self) -> float | None:
        if not self.delays_s:
            return None
        s = sorted(self.delays_s)
        return s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]

    def as_dict(self) -> dict:
        return {
            "ground_truth_events": self.ground_truth,
            "detected_events": self.detected,
            "true_positives": self.true_positives,
            "false_alarms": self.false_alarms,
            "detection_rate": round(self.detection_rate, 3),
            "false_alarms_per_day": round(self.false_alarms_per_day, 2),
            "median_detection_delay_s": self.median_delay_s,
            "p95_detection_delay_s": self.p95_delay_s,
        }


def _matches(d: DetectedEvent, gt: GroundTruth, spatial_slack_nm: float, time_slack_s: float) -> bool:
    if d.kind != gt.kind:
        return False
    d_end = d.closed_at if d.closed_at is not None else float("inf")
    if d.confirmed_at > gt.end + time_slack_s or d_end < gt.start:
        return False
    for c in d.cells:
        lat, lon = h3.cell_to_latlng(c)
        if haversine_nm(lat, lon, gt.lat, gt.lon) <= gt.radius_nm + spatial_slack_nm:
            return True
    return False


def score(
    detected: list[DetectedEvent],
    truth: list[GroundTruth],
    duration_s: float,
    spatial_slack_nm: float = 60.0,
    time_slack_s: float = 1800.0,
) -> Score:
    matched_detections: set[str] = set()
    delays: list[float] = []
    matches: list[tuple[str, str]] = []
    tp = 0
    for gt in truth:
        hits = [d for d in detected if _matches(d, gt, spatial_slack_nm, time_slack_s)]
        if hits:
            tp += 1
            first = min(hits, key=lambda d: d.confirmed_at)
            delays.append(max(0.0, first.confirmed_at - gt.start))
            for d in hits:
                matched_detections.add(d.id)
                matches.append((gt.label, d.id))
    false_alarms = sum(1 for d in detected if d.id not in matched_detections)
    days = max(duration_s / 86400, 1e-9)
    return Score(
        ground_truth=len(truth),
        detected=len(detected),
        true_positives=tp,
        false_alarms=false_alarms,
        detection_rate=tp / len(truth) if truth else 0.0,
        false_alarms_per_day=false_alarms / days,
        delays_s=delays,
        matches=matches,
    )
