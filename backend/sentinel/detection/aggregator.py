from __future__ import annotations

import h3

from sentinel.detection.tracker import Vote
from sentinel.models import CellStat, Observation, SpoofReport


def pct_bad(bad: int, total: int) -> float:
    """gpsjam's sparse-safe share: subtracting one bad aircraft suppresses single faulty transponders."""
    if total <= 0:
        return 0.0
    return round(100.0 * max(0, bad - 1) / total, 2)


class CellAggregator:
    """Sliding-window H3 cell statistics with one vote per aircraft per cell."""

    def __init__(self, resolution: int, window_seconds: int):
        self.resolution = resolution
        self.window = window_seconds
        # cell -> aircraft hex -> [last_ts, good_reports, bad_reports]
        self.votes: dict[str, dict[str, list]] = {}
        # cell -> aircraft hex -> last spoof ts
        self.spoofs: dict[str, dict[str, float]] = {}

    def cell_for(self, lat: float, lon: float) -> str:
        return h3.latlng_to_cell(lat, lon, self.resolution)

    def add(self, o: Observation, vote: Vote) -> None:
        if vote == Vote.NONE:
            return
        per_cell = self.votes.setdefault(self.cell_for(o.lat, o.lon), {})
        entry = per_cell.get(o.hex)
        if entry is None:
            entry = per_cell[o.hex] = [o.ts, 0, 0]
        entry[0] = max(entry[0], o.ts)
        if vote == Vote.GOOD:
            entry[1] += 1
        else:
            entry[2] += 1

    def add_spoof(self, r: SpoofReport) -> None:
        # Attribute to the last trusted position: the destination of the jump is the false one.
        self.spoofs.setdefault(self.cell_for(r.from_lat, r.from_lon), {})[r.hex] = r.ts

    def expire(self, now: float) -> None:
        cutoff = now - self.window
        for cell in list(self.votes):
            per_cell = self.votes[cell]
            for hx in [h for h, e in per_cell.items() if e[0] < cutoff]:
                del per_cell[hx]
            if not per_cell:
                del self.votes[cell]
        for cell in list(self.spoofs):
            per_cell = self.spoofs[cell]
            for hx in [h for h, ts in per_cell.items() if ts < cutoff]:
                del per_cell[hx]
            if not per_cell:
                del self.spoofs[cell]

    def snapshot(self, now: float) -> dict[str, CellStat]:
        self.expire(now)
        out: dict[str, CellStat] = {}
        for cell, per_cell in self.votes.items():
            bad = frozenset(h for h, (_, good_n, bad_n) in per_cell.items() if bad_n > 0 and bad_n >= good_n)
            total = len(per_cell)
            out[cell] = CellStat(cell=cell, total=total, bad=len(bad), pct_bad=pct_bad(len(bad), total), bad_hexes=bad)
        for cell, per_cell in self.spoofs.items():
            spoofed = frozenset(per_cell)
            stat = out.get(cell)
            if stat is None:
                out[cell] = CellStat(cell=cell, total=0, bad=0, pct_bad=0.0, spoofed=len(spoofed), spoofed_hexes=spoofed)
            else:
                stat.spoofed = len(spoofed)
                stat.spoofed_hexes = spoofed
        return out
