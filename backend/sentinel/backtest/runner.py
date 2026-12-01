from __future__ import annotations

import random
import statistics
from datetime import datetime

from sentinel.backtest.replay import GroundTruth, replay, score
from sentinel.backtest.synthetic import Emitter, generate
from sentinel.config import Settings, get_detection_settings
from sentinel.detection.geo import destination
from sentinel.models import EventKind, Observation
from sentinel.storage.db import create_pool


def random_emitters(
    rng: random.Random, start: float, duration_s: float, center: tuple[float, float]
) -> list[Emitter]:
    emitters = []
    for _ in range(rng.choice([0, 1, 1, 2, 3])):
        lat, lon = destination(center[0], center[1], rng.uniform(0, 360), rng.uniform(0, 150))
        t0 = start + rng.uniform(0.1, 0.6) * duration_s
        length = rng.uniform(30, 120) * 60
        emitters.append(
            Emitter(
                EventKind.JAMMING, lat, lon, rng.uniform(40, 120), t0, min(t0 + length, start + duration_s)
            )
        )
    if rng.random() < 0.3:
        lat, lon = destination(center[0], center[1], rng.uniform(0, 360), rng.uniform(0, 120))
        flat, flon = destination(lat, lon, rng.uniform(0, 360), rng.uniform(80, 200))
        t0 = start + rng.uniform(0.1, 0.6) * duration_s
        emitters.append(
            Emitter(
                EventKind.SPOOFING,
                lat,
                lon,
                rng.uniform(40, 80),
                t0,
                t0 + rng.uniform(30, 90) * 60,
                flat,
                flon,
            )
        )
    return emitters


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 1)


def run_synthetic_backtest(seeds: int = 10, hours: float = 4) -> dict:
    settings = get_detection_settings()
    start = 1_800_000_000.0
    duration = hours * 3600
    # One detected event can cover several nearby emitters, so detected_events may be below true_positives.
    totals = {"ground_truth": 0, "true_positives": 0, "false_alarms": 0, "detected_events": 0}
    delays: list[float] = []
    throughputs: list[float] = []
    observations = 0
    runs = []
    for seed in range(seeds):
        rng = random.Random(seed)
        center = (rng.uniform(35, 65), rng.uniform(-10, 40))
        emitters = random_emitters(rng, start, duration, center)
        sc = generate(
            seed=seed,
            start=start,
            duration_s=int(duration),
            center=center,
            emitters=emitters,
            flights_per_hour=rng.randint(120, 320),
        )
        result = replay(sc.observations, settings, end=sc.end)
        truth = [
            GroundTruth(e.kind, e.lat, e.lon, e.radius_nm, e.start, e.end, f"{seed}:{i}")
            for i, e in enumerate(emitters)
        ]
        s = score(result.events, truth, duration)
        totals["ground_truth"] += s.ground_truth
        totals["true_positives"] += s.true_positives
        totals["false_alarms"] += s.false_alarms
        totals["detected_events"] += s.detected
        delays.extend(s.delays_s)
        throughputs.append(result.throughput)
        observations += result.observations
        runs.append(
            {"seed": seed, "emitters": len(emitters), "observations": result.observations, **s.as_dict()}
        )

    days = seeds * duration / 86400
    return {
        "kind": "synthetic",
        "note": "Synthetic traffic with known emitters; measures pipeline behavior, not real-world accuracy.",
        "settings": settings.model_dump(),
        "scenarios": seeds,
        "simulated_hours": seeds * hours,
        "observations": observations,
        **totals,
        "detection_rate": round(totals["true_positives"] / totals["ground_truth"], 3)
        if totals["ground_truth"]
        else None,
        "false_alarms_per_day": round(totals["false_alarms"] / days, 2),
        "median_detection_delay_s": round(statistics.median(delays), 1) if delays else None,
        "p95_detection_delay_s": _pct(delays, 0.95),
        "median_replay_throughput_obs_per_s": round(statistics.median(throughputs)),
        "runs": runs,
    }


async def run_archive_backtest(settings: Settings, start: str | None, end: str | None) -> dict:
    """Replay archived positions through the detector and score against ground_truth_events."""
    det = get_detection_settings()
    pool = await create_pool(settings.database_url)
    try:
        async with pool.acquire() as conn:
            bounds = await conn.fetchrow("SELECT min(time) AS lo, max(time) AS hi FROM positions")
            lo = datetime.fromisoformat(start) if start else bounds["lo"]
            hi = datetime.fromisoformat(end) if end else bounds["hi"]
            if lo is None:
                return {"kind": "archive", "error": "no archived positions"}
            truth_rows = await conn.fetch(
                "SELECT * FROM ground_truth_events WHERE starts_at < $2 AND ends_at > $1", lo, hi
            )
            observations: list[Observation] = []
            async with conn.transaction():
                cursor = conn.cursor(
                    """
                    SELECT time, hex, lat, lon, alt_baro, on_ground, nic, nac_p, gps_ok_before, pos_type, source
                    FROM positions WHERE time >= $1 AND time <= $2 ORDER BY time
                    """,
                    lo,
                    hi,
                    prefetch=10_000,
                )
                async for r in cursor:
                    observations.append(
                        Observation(
                            ts=r["time"].timestamp(),
                            hex=r["hex"],
                            lat=r["lat"],
                            lon=r["lon"],
                            alt_baro=r["alt_baro"],
                            on_ground=r["on_ground"],
                            nic=r["nic"],
                            nac_p=r["nac_p"],
                            gps_ok_before=r["gps_ok_before"].timestamp() if r["gps_ok_before"] else None,
                            pos_type=r["pos_type"],
                            source=r["source"],
                        )
                    )
    finally:
        await pool.close()

    result = replay(observations, det, end=hi.timestamp())
    truth = [
        GroundTruth(
            EventKind(r["kind"]),
            r["lat"],
            r["lon"],
            r["radius_nm"],
            r["starts_at"].timestamp(),
            r["ends_at"].timestamp(),
            r["label"],
        )
        for r in truth_rows
    ]
    s = score(result.events, truth, hi.timestamp() - lo.timestamp())
    return {
        "kind": "archive",
        "from": lo.isoformat(),
        "to": hi.isoformat(),
        "observations": result.observations,
        "replay_throughput_obs_per_s": round(result.throughput),
        "replay_speedup": round(result.speedup),
        **s.as_dict(),
        "events": [
            {
                "id": e.id,
                "kind": str(e.kind),
                "confirmed_at": datetime.fromtimestamp(e.confirmed_at).isoformat(),
                "closed_at": datetime.fromtimestamp(e.closed_at).isoformat() if e.closed_at else None,
                "cells": len(e.cells),
                "peak_pct_bad": e.peak_pct_bad,
                "max_affected": e.max_affected,
            }
            for e in result.events
        ],
        "matches": s.matches,
    }
