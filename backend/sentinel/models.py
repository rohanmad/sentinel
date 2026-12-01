from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class EventKind(StrEnum):
    JAMMING = "jamming"
    SPOOFING = "spoofing"


class EventStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    CLOSED = "closed"


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


def severity_for(pct_bad: float) -> Severity:
    if pct_bad > 10:
        return Severity.HIGH
    if pct_bad >= 2:
        return Severity.MEDIUM
    return Severity.LOW


@dataclass(slots=True)
class Observation:
    """One aircraft position report, normalized from a source feed."""

    ts: float
    hex: str
    lat: float
    lon: float
    alt_baro: int | None
    on_ground: bool
    nic: int | None
    nac_p: int | None
    gps_ok_before: float | None
    pos_type: str
    source: str
    flight: str | None = None
    gs: float | None = None


@dataclass(slots=True)
class CellStat:
    cell: str
    total: int
    bad: int
    pct_bad: float
    spoofed: int = 0
    bad_hexes: frozenset[str] = frozenset()
    spoofed_hexes: frozenset[str] = frozenset()

    @property
    def severity(self) -> Severity:
        return severity_for(self.pct_bad)


@dataclass(slots=True)
class SpoofReport:
    ts: float
    hex: str
    from_lat: float
    from_lon: float
    to_lat: float
    to_lon: float
    implied_speed_kt: float
    jump_nm: float
    recovery: bool = False

    @property
    def true_position(self) -> tuple[float, float]:
        """Onset jumps start at the real position; recovery jumps end at it."""
        if self.recovery:
            return self.to_lat, self.to_lon
        return self.from_lat, self.from_lon


@dataclass
class Event:
    id: str
    kind: EventKind
    status: EventStatus
    opened_at: float
    updated_at: float
    cells: set[str] = field(default_factory=set)
    peak_pct_bad: float = 0.0
    current_pct_bad: float = 0.0
    affected_aircraft: set[str] = field(default_factory=set)
    max_affected: int = 0
    confirmed_at: float | None = None
    closed_at: float | None = None
    last_anomalous_at: float = 0.0
    consecutive_ticks: int = 0
    region: str | None = None
    merged_into: str | None = None

    @property
    def severity(self) -> Severity:
        return severity_for(self.peak_pct_bad)
