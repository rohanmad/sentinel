from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

import h3

from sentinel.config import DetectionSettings
from sentinel.detection.aggregator import pct_bad
from sentinel.detection.geo import haversine_nm
from sentinel.models import CellStat, Event, EventKind, EventStatus, severity_for


class Change(StrEnum):
    OPENED = "opened"
    UPDATED = "updated"
    ESCALATED = "escalated"
    CLOSED = "closed"


@dataclass(slots=True)
class EventChange:
    change: Change
    event: Event


def connected_components(cells: Iterable[str], ring: int) -> list[set[str]]:
    """Group cells that lie within `ring` steps of each other on the H3 grid."""
    remaining = set(cells)
    components: list[set[str]] = []
    while remaining:
        seed = remaining.pop()
        comp = {seed}
        frontier = [seed]
        while frontier:
            c = frontier.pop()
            for n in h3.grid_disk(c, ring):
                if n in remaining:
                    remaining.remove(n)
                    comp.add(n)
                    frontier.append(n)
        components.append(comp)
    return components


class EventDetector:
    """Turns anomalous cells into events with a lifecycle: pending -> active -> closed.

    Hysteresis: a cell opens at `open_pct` but an event keeps it while it stays above `close_pct`.
    An event is confirmed after `confirm_ticks` consecutive anomalous ticks, and closes after
    `close_grace_seconds` with no anomalous cells. Pending events that never confirm are dropped.
    """

    def __init__(self, settings: DetectionSettings, kind: EventKind):
        self.s = settings
        self.kind = kind
        self.events: dict[str, Event] = {}

    def _counts(self, stat: CellStat) -> tuple[int, int, frozenset[str]]:
        if self.kind == EventKind.JAMMING:
            return stat.bad, stat.total, stat.bad_hexes
        return stat.spoofed, max(stat.total, stat.spoofed), stat.spoofed_hexes

    def _opens(self, stat: CellStat) -> bool:
        if self.kind == EventKind.SPOOFING:
            return stat.spoofed >= self.s.spoof_min_aircraft
        return (
            stat.total >= self.s.min_aircraft_per_cell
            and stat.bad >= self.s.min_bad_aircraft
            and stat.pct_bad >= self.s.open_pct
        )

    def _sustains(self, stat: CellStat) -> bool:
        if self.kind == EventKind.SPOOFING:
            return stat.spoofed >= 1
        return stat.total >= self.s.min_aircraft_per_cell and stat.pct_bad >= self.s.close_pct

    def update(self, now: float, stats: dict[str, CellStat]) -> list[EventChange]:
        live = [e for e in self.events.values() if e.status != EventStatus.CLOSED]
        owned: dict[str, Event] = {}
        for e in live:
            for c in e.cells:
                owned[c] = e

        anomalous = {
            c for c, st in stats.items() if self._opens(st) or (c in owned and self._sustains(st))
        }
        components = connected_components(anomalous, self.s.merge_ring)

        # Group components that touch the same live event (an event may span several components while
        # it grows or fades), and events bridged by one component (two fragments that grew together).
        parent: dict[str, str] = {}

        def find(x: str) -> str:
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        match_ring = self.s.merge_ring + 1
        for i, comp in enumerate(components):
            key = f"comp:{i}"
            find(key)
            for c in comp:
                for n in h3.grid_disk(c, match_ring):
                    e = owned.get(n)
                    if e is not None:
                        parent[find(key)] = find(e.id)

        groups: dict[str, tuple[list[set[str]], set[str]]] = {}
        for i, comp in enumerate(components):
            root = find(f"comp:{i}")
            groups.setdefault(root, ([], set()))[0].append(comp)
        for e in live:
            root = find(e.id)
            if root in groups:
                groups[root][1].add(e.id)

        changes: list[EventChange] = []
        matched: set[str] = set()
        for comps, event_ids in groups.values():
            cells = set().union(*comps)
            if event_ids:
                ranked = sorted(
                    (self.events[i] for i in event_ids),
                    key=lambda e: (e.status != EventStatus.ACTIVE, e.opened_at),
                )
                event = ranked[0]
                for other in ranked[1:]:
                    matched.add(other.id)
                    event.affected_aircraft |= other.affected_aircraft
                    event.peak_pct_bad = max(event.peak_pct_bad, other.peak_pct_bad)
                    if other.status == EventStatus.ACTIVE:
                        other.status = EventStatus.CLOSED
                        other.closed_at = now
                        other.updated_at = now
                        other.merged_into = event.id
                        changes.append(EventChange(Change.CLOSED, other))
                    else:
                        del self.events[other.id]
            else:
                event = Event(
                    id=uuid.uuid4().hex[:12],
                    kind=self.kind,
                    status=EventStatus.PENDING,
                    opened_at=now,
                    updated_at=now,
                )
                self.events[event.id] = event
            matched.add(event.id)
            change = self._apply(event, cells, stats, now)
            if change == Change.OPENED:
                host = self._nearby_active(event)
                if host is not None:
                    host.cells |= event.cells
                    host.affected_aircraft |= event.affected_aircraft
                    host.max_affected = max(host.max_affected, len(host.affected_aircraft))
                    host.peak_pct_bad = max(host.peak_pct_bad, event.peak_pct_bad)
                    host.last_anomalous_at = now
                    host.updated_at = now
                    matched.add(host.id)
                    del self.events[event.id]
                    changes.append(EventChange(Change.UPDATED, host))
                    continue
            if change is not None:
                changes.append(EventChange(change, event))

        for e in list(self.events.values()):
            if e.id in matched or e.status == EventStatus.CLOSED:
                continue
            e.consecutive_ticks = 0
            if now - e.last_anomalous_at >= self.s.close_grace_seconds:
                if e.status == EventStatus.PENDING:
                    del self.events[e.id]
                else:
                    e.status = EventStatus.CLOSED
                    e.closed_at = now
                    e.updated_at = now
                    e.current_pct_bad = 0.0
                    changes.append(EventChange(Change.CLOSED, e))

        for e in [e for e in self.events.values() if e.status == EventStatus.CLOSED]:
            del self.events[e.id]
        return changes

    def _apply(self, e: Event, comp: set[str], stats: dict[str, CellStat], now: float) -> Change | None:
        bad = total = 0
        hexes: set[str] = set()
        for c in comp:
            b, t, hx = self._counts(stats[c])
            bad += b
            total += t
            hexes |= hx
        pct = pct_bad(bad, total) if self.kind == EventKind.JAMMING else round(100.0 * bad / max(total, 1), 2)

        prev_severity = severity_for(e.peak_pct_bad)
        e.cells = set(comp)
        e.current_pct_bad = pct
        e.peak_pct_bad = max(e.peak_pct_bad, pct)
        e.affected_aircraft |= hexes
        e.max_affected = max(e.max_affected, len(hexes))
        e.last_anomalous_at = now
        e.consecutive_ticks += 1
        e.updated_at = now

        if e.status == EventStatus.PENDING:
            if e.consecutive_ticks >= self.s.confirm_ticks:
                e.status = EventStatus.ACTIVE
                e.confirmed_at = now
                return Change.OPENED
            return None
        if severity_for(e.peak_pct_bad) != prev_severity:
            return Change.ESCALATED
        return Change.UPDATED

    def _nearby_active(self, e: Event) -> Event | None:
        """Interference confirmed close to an existing event is treated as part of that event."""
        mine = [h3.cell_to_latlng(c) for c in e.cells]
        best, best_d = None, self.s.attach_distance_nm
        for other in self.events.values():
            if other.id == e.id or other.status != EventStatus.ACTIVE:
                continue
            for c in other.cells:
                olat, olon = h3.cell_to_latlng(c)
                d = min(haversine_nm(lat, lon, olat, olon) for lat, lon in mine)
                if d <= best_d:
                    best, best_d = other, d
        return best

    def active(self) -> list[Event]:
        return [e for e in self.events.values() if e.status == EventStatus.ACTIVE]
