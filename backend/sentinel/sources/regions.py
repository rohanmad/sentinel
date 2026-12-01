from __future__ import annotations

from dataclasses import dataclass

from sentinel.detection.geo import haversine_nm


@dataclass(frozen=True, slots=True)
class Region:
    name: str
    lat: float
    lon: float
    radius_nm: int = 250


# Areas with frequently reported GNSS interference, plus a quiet control region (San Diego).
DEFAULT_REGIONS: tuple[Region, ...] = (
    Region("Southern Baltic / Kaliningrad", 55.0, 20.0),
    Region("Gulf of Finland", 59.6, 26.5),
    Region("Central Baltic / Gotland", 57.3, 17.5),
    Region("Northern Norway / Finnmark", 69.8, 27.0),
    Region("Black Sea West", 44.3, 30.0),
    Region("Black Sea East", 43.5, 37.5),
    Region("Eastern Mediterranean / Cyprus", 34.8, 33.5),
    Region("Levant", 32.5, 35.5),
    Region("Persian Gulf", 26.5, 52.0),
    Region("Nevada / China Lake ranges", 36.5, -116.5),
    Region("White Sands / New Mexico", 33.0, -106.5),
    Region("San Diego (control)", 32.8, -117.2),
)


def load_regions(spec: str) -> tuple[Region, ...]:
    """`default`, or `name:lat:lon[:radius];...`."""
    if not spec or spec == "default":
        return DEFAULT_REGIONS
    regions = []
    for part in spec.split(";"):
        fields = part.strip().split(":")
        if len(fields) < 3:
            continue
        radius = int(fields[3]) if len(fields) > 3 else 250
        regions.append(Region(fields[0], float(fields[1]), float(fields[2]), min(radius, 250)))
    return tuple(regions)


def nearest_region(lat: float, lon: float, regions: tuple[Region, ...]) -> str | None:
    best, best_d = None, float("inf")
    for r in regions:
        d = haversine_nm(lat, lon, r.lat, r.lon)
        if d < best_d:
            best, best_d = r, d
    if best is None or best_d > best.radius_nm * 1.5:
        return None
    return best.name
