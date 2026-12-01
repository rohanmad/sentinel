from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from sentinel.config import DetectionSettings
from sentinel.detection.geo import haversine_nm
from sentinel.models import Observation, SpoofReport

# Position types where the reported position and integrity come from the aircraft's own GNSS receiver.
# MLAT, TIS-B and "other" positions are computed on the ground and report NIC 0 regardless of GPS health.
OWN_GNSS_TYPES = frozenset({"adsb_icao", "adsr_icao"})


class Vote(IntEnum):
    NONE = 0
    GOOD = 1
    BAD = 2


@dataclass(slots=True)
class AircraftState:
    flight_start: float
    last_ts: float
    witness: bool = False
    degraded_since: float | None = None
    last_lat: float | None = None
    last_lon: float | None = None
    last_pos_ts: float | None = None
    spoofed_since: float | None = None


@dataclass(slots=True)
class Classification:
    vote: Vote
    spoof: SpoofReport | None = None


class AircraftTracker:
    """Per-aircraft state: witness eligibility, interference onset, and kinematic spoofing checks."""

    def __init__(self, settings: DetectionSettings):
        self.s = settings
        self.states: dict[str, AircraftState] = {}

    def classify(self, o: Observation) -> Classification | None:
        """Returns None for duplicate or out-of-order reports, which callers should drop."""
        st = self.states.get(o.hex)
        if st is None or o.ts - st.last_ts > self.s.flight_gap_seconds:
            st = AircraftState(flight_start=o.ts, last_ts=o.ts - 1e-6)
            self.states[o.hex] = st
        if o.ts <= st.last_ts:
            return None
        st.last_ts = o.ts

        if o.on_ground or (o.alt_baro is not None and o.alt_baro < self.s.min_altitude_ft):
            return Classification(Vote.NONE)

        gps_lost = o.gps_ok_before is not None
        own_gnss = o.pos_type in OWN_GNSS_TYPES
        spoof = self._check_spoof(st, o) if own_gnss else None
        if spoof is not None:
            if st.spoofed_since is None:
                st.spoofed_since = o.ts
            else:
                # A second jump returns the aircraft to its true track: the destination is the real position.
                spoof.recovery = True
                st.spoofed_since = None
        elif st.spoofed_since is not None and o.ts - st.spoofed_since > self.s.spoof_max_duration_seconds:
            st.spoofed_since = None
        if st.spoofed_since is not None:
            # Positions after a spoofing jump may be false; don't let them vote in the cells they claim.
            return Classification(Vote.NONE, spoof)

        if not own_gnss and not gps_lost:
            return Classification(Vote.NONE, spoof)
        if o.nic is None and not gps_lost:
            return Classification(Vote.NONE, spoof)

        degraded = (
            gps_lost
            or (o.nic is not None and o.nic < self.s.nic_good_min)
            or (o.nac_p is not None and o.nac_p < self.s.nacp_good_min)
        )
        if not degraded:
            st.witness = True
            st.degraded_since = None
            return Classification(Vote.GOOD, spoof)

        if gps_lost:
            # The feed's gpsOkBefore proves GNSS was healthy earlier in this flight.
            st.witness = True
            if st.degraded_since is None:
                st.degraded_since = min(o.gps_ok_before, o.ts)
        if not st.witness:
            return Classification(Vote.NONE, spoof)
        if st.degraded_since is None:
            st.degraded_since = o.ts
        if o.ts - st.degraded_since <= self.s.onset_window_seconds:
            return Classification(Vote.BAD, spoof)
        return Classification(Vote.NONE, spoof)

    def _check_spoof(self, st: AircraftState, o: Observation) -> SpoofReport | None:
        report = None
        if st.last_pos_ts is not None and o.ts > st.last_pos_ts:
            dist = haversine_nm(st.last_lat, st.last_lon, o.lat, o.lon)
            dt_h = (o.ts - st.last_pos_ts) / 3600
            speed = dist / dt_h
            if dist >= self.s.spoof_min_jump_nm and speed >= self.s.spoof_max_speed_kt:
                report = SpoofReport(
                    ts=o.ts,
                    hex=o.hex,
                    from_lat=st.last_lat,
                    from_lon=st.last_lon,
                    to_lat=o.lat,
                    to_lon=o.lon,
                    implied_speed_kt=round(speed, 1),
                    jump_nm=round(dist, 2),
                )
        st.last_lat, st.last_lon, st.last_pos_ts = o.lat, o.lon, o.ts
        return report

    def expire(self, now: float) -> int:
        stale = [h for h, st in self.states.items() if now - st.last_ts > self.s.flight_gap_seconds]
        for h in stale:
            del self.states[h]
        return len(stale)
