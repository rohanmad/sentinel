"""Synthetic traffic with known interference, for tests, benchmarks and threshold tuning.

Results on synthetic data measure the pipeline's behavior against a known answer. They are not
evidence of real-world accuracy; real backtests use archived data scored against reported events.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from sentinel.detection.geo import destination, haversine_nm
from sentinel.models import EventKind, Observation


@dataclass(frozen=True, slots=True)
class Emitter:
    kind: EventKind
    lat: float
    lon: float
    radius_nm: float
    start: float
    end: float
    # Spoofers move victims' reported positions to this point.
    fake_lat: float | None = None
    fake_lon: float | None = None


@dataclass(slots=True)
class Scenario:
    observations: list[Observation]
    emitters: list[Emitter]
    start: float
    end: float
    bbox: tuple[float, float, float, float]
    stats: dict[str, int] = field(default_factory=dict)


def generate(
    *,
    seed: int = 7,
    start: float = 1_800_000_000.0,
    duration_s: int = 4 * 3600,
    center: tuple[float, float] = (55.0, 20.0),
    extent_nm: float = 250.0,
    flights_per_hour: int = 220,
    report_interval_s: float = 30.0,
    faulty_avionics_rate: float = 0.02,
    mlat_rate: float = 0.08,
    emitters: list[Emitter] | None = None,
) -> Scenario:
    rng = random.Random(seed)
    clat, clon = center
    if emitters is None:
        emitters = [
            Emitter(EventKind.JAMMING, clat + 0.6, clon + 1.0, 90, start + 3600, start + 2.5 * 3600),
        ]

    obs: list[Observation] = []
    n_flights = int(flights_per_hour * duration_s / 3600)
    for _ in range(n_flights):
        hx = f"{rng.getrandbits(24):06x}"
        t0 = start + rng.uniform(-1800, duration_s)
        entry_bearing = rng.uniform(0, 360)
        lat, lon = destination(clat, clon, entry_bearing, extent_nm * rng.uniform(0.7, 1.0))
        heading = (entry_bearing + 180 + rng.uniform(-40, 40)) % 360
        speed_kt = rng.uniform(380, 480)
        alt = rng.choice(range(24000, 41000, 1000))
        faulty = rng.random() < faulty_avionics_rate
        mlat = rng.random() < mlat_rate
        flight_len_s = 2 * extent_nm / speed_kt * 3600
        t = t0
        while t < t0 + flight_len_s:
            if start <= t <= start + duration_s:
                elapsed_h = (t - t0) / 3600
                plat, plon = destination(lat, lon, heading, speed_kt * elapsed_h)
                nic, nacp, gps_ok_before = 8, 10, None
                rep_lat, rep_lon = plat, plon
                for em in emitters:
                    if em.start <= t <= em.end and haversine_nm(plat, plon, em.lat, em.lon) <= em.radius_nm:
                        if em.kind == EventKind.JAMMING:
                            nic, nacp = 0, 0
                        elif em.fake_lat is not None:
                            rep_lat, rep_lon = em.fake_lat, em.fake_lon
                if faulty:
                    nic, nacp = 0, 0
                pos_type = "mlat" if mlat else "adsb_icao"
                if mlat:
                    nic, nacp = 0, 0
                obs.append(
                    Observation(
                        ts=t + rng.uniform(0, 2),
                        hex=hx,
                        lat=rep_lat,
                        lon=rep_lon,
                        alt_baro=alt,
                        on_ground=False,
                        nic=nic,
                        nac_p=nacp,
                        gps_ok_before=gps_ok_before,
                        pos_type=pos_type,
                        source="synthetic",
                        gs=speed_kt,
                    )
                )
            t += report_interval_s

    obs.sort(key=lambda o: o.ts)
    lat_span = extent_nm / 60
    lon_span = lat_span * 2
    return Scenario(
        observations=obs,
        emitters=emitters,
        start=start,
        end=start + duration_s,
        bbox=(clon - lon_span, clat - lat_span, clon + lon_span, clat + lat_span),
        stats={"flights": n_flights, "observations": len(obs)},
    )
