from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

import h3

from sentinel.config import DetectionSettings
from sentinel.detection.aggregator import CellAggregator
from sentinel.detection.events import EventChange, EventDetector
from sentinel.detection.tracker import AircraftTracker, Vote
from sentinel.models import CellStat, EventKind, Observation, SpoofReport
from sentinel.sources.regions import Region, nearest_region


@dataclass(slots=True)
class IngestResult:
    accepted: list[Observation] = field(default_factory=list)
    votes: list[Vote] = field(default_factory=list)
    spoofs: list[SpoofReport] = field(default_factory=list)
    duplicates: int = 0
    good: int = 0
    bad: int = 0


@dataclass(slots=True)
class TickResult:
    now: float
    cells: dict[str, CellStat]
    changes: list[EventChange]


class Processor:
    """The complete detection pipeline as a pure, clock-injected state machine.

    The live service and the backtest replay both drive this class, so backtest results
    describe exactly the code that runs in production.
    """

    def __init__(self, settings: DetectionSettings, regions: tuple[Region, ...] = ()):
        self.s = settings
        self.regions = regions
        self.tracker = AircraftTracker(settings)
        self.aggregator = CellAggregator(settings.h3_resolution, settings.window_seconds)
        self.jamming = EventDetector(settings, EventKind.JAMMING)
        self.spoofing = EventDetector(settings, EventKind.SPOOFING)

    def ingest(self, observations: Iterable[Observation]) -> IngestResult:
        result = IngestResult()
        for o in sorted(observations, key=lambda x: x.ts):
            c = self.tracker.classify(o)
            if c is None:
                result.duplicates += 1
                continue
            result.accepted.append(o)
            result.votes.append(c.vote)
            if c.vote == Vote.GOOD:
                result.good += 1
            elif c.vote == Vote.BAD:
                result.bad += 1
            self.aggregator.add(o, c.vote)
            if c.spoof is not None:
                result.spoofs.append(c.spoof)
                self.aggregator.add_spoof(c.spoof)
        return result

    def tick(self, now: float) -> TickResult:
        self.tracker.expire(now)
        cells = self.aggregator.snapshot(now)
        changes = self.jamming.update(now, cells) + self.spoofing.update(now, cells)
        for ch in changes:
            if ch.event.region is None and ch.event.cells:
                lat, lon = centroid(ch.event.cells)
                ch.event.region = nearest_region(lat, lon, self.regions)
        return TickResult(now=now, cells=cells, changes=changes)


def centroid(cells: Iterable[str]) -> tuple[float, float]:
    pts = [h3.cell_to_latlng(c) for c in cells]
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
