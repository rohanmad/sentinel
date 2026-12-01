import h3
import pytest

from sentinel.backtest.replay import GroundTruth, replay, score
from sentinel.backtest.synthetic import Emitter, generate
from sentinel.config import DetectionSettings
from sentinel.detection.aggregator import CellAggregator, pct_bad
from sentinel.detection.events import Change, EventDetector, connected_components
from sentinel.detection.tracker import AircraftTracker, Vote
from sentinel.models import CellStat, EventKind, EventStatus, Observation
from sentinel.sources.readsb import parse_response


def obs(hx="abc123", ts=1000.0, lat=55.0, lon=20.0, nic=8, nac_p=10, pos_type="adsb_icao", **kw):
    return Observation(
        ts=ts,
        hex=hx,
        lat=lat,
        lon=lon,
        alt_baro=kw.pop("alt_baro", 35000),
        on_ground=kw.pop("on_ground", False),
        nic=nic,
        nac_p=nac_p,
        gps_ok_before=kw.pop("gps_ok_before", None),
        pos_type=pos_type,
        source="test",
    )


@pytest.fixture
def s():
    return DetectionSettings()


class TestTracker:
    def test_good_then_degraded_is_bad(self, s):
        t = AircraftTracker(s)
        assert t.classify(obs(ts=1000)).vote == Vote.GOOD
        assert t.classify(obs(ts=1030, nic=0, nac_p=0)).vote == Vote.BAD

    def test_never_good_aircraft_is_not_a_witness(self, s):
        t = AircraftTracker(s)
        assert t.classify(obs(ts=1000, nic=0, nac_p=0)).vote == Vote.NONE
        assert t.classify(obs(ts=1030, nic=0, nac_p=0)).vote == Vote.NONE

    def test_mlat_positions_do_not_vote(self, s):
        t = AircraftTracker(s)
        assert t.classify(obs(ts=1000, pos_type="mlat", nic=0, nac_p=0)).vote == Vote.NONE

    def test_gps_ok_before_counts_even_on_mlat(self, s):
        t = AircraftTracker(s)
        c = t.classify(obs(ts=1000, pos_type="mlat", nic=0, nac_p=0, gps_ok_before=900.0))
        assert c.vote == Vote.BAD

    def test_onset_window_expires(self, s):
        t = AircraftTracker(s)
        t.classify(obs(ts=1000))
        assert t.classify(obs(ts=1030, nic=0)).vote == Vote.BAD
        late = 1030 + s.onset_window_seconds + 30
        assert t.classify(obs(ts=late, nic=0)).vote == Vote.NONE

    def test_ground_and_low_altitude_ignored(self, s):
        t = AircraftTracker(s)
        assert t.classify(obs(ts=1000, on_ground=True, alt_baro=None)).vote == Vote.NONE
        assert t.classify(obs(ts=1030, alt_baro=500)).vote == Vote.NONE

    def test_duplicates_rejected(self, s):
        t = AircraftTracker(s)
        assert t.classify(obs(ts=1000)) is not None
        assert t.classify(obs(ts=1000)) is None
        assert t.classify(obs(ts=999)) is None

    def test_kinematic_jump_is_spoof(self, s):
        t = AircraftTracker(s)
        t.classify(obs(ts=1000, lat=55.0, lon=20.0))
        c = t.classify(obs(ts=1030, lat=56.0, lon=20.0))  # 60 nm in 30 s
        assert c.spoof is not None
        assert c.spoof.jump_nm == pytest.approx(60, abs=1)
        assert c.vote == Vote.NONE

    def test_normal_flight_is_not_spoof(self, s):
        t = AircraftTracker(s)
        t.classify(obs(ts=1000, lat=55.0, lon=20.0))
        assert t.classify(obs(ts=1030, lat=55.06, lon=20.0)).spoof is None


class TestAggregator:
    def test_pct_bad_minus_one_correction(self):
        assert pct_bad(1, 10) == 0.0
        assert pct_bad(3, 10) == 20.0
        assert pct_bad(0, 0) == 0.0

    def test_one_vote_per_aircraft(self, s):
        agg = CellAggregator(4, 1800)
        for i in range(5):
            agg.add(obs(ts=1000 + i), Vote.BAD)
        agg.add(obs(hx="other", ts=1000), Vote.GOOD)
        stat = next(iter(agg.snapshot(1010).values()))
        assert stat.total == 2
        assert stat.bad == 1

    def test_window_expiry(self):
        agg = CellAggregator(4, 600)
        agg.add(obs(ts=1000), Vote.GOOD)
        assert agg.snapshot(1500)
        assert not agg.snapshot(1700)


def _stat(cell, total, bad):
    return CellStat(cell, total, bad, pct_bad(bad, total), bad_hexes=frozenset(f"h{i}" for i in range(bad)))


class TestEvents:
    cell = h3.latlng_to_cell(55.0, 20.0, 4)

    def test_lifecycle_with_confirmation_and_grace(self, s):
        d = EventDetector(s, EventKind.JAMMING)
        hot = {self.cell: _stat(self.cell, 20, 8)}
        assert d.update(0, hot) == []
        changes = d.update(30, hot)
        assert [c.change for c in changes] == [Change.OPENED]
        assert d.update(60, {}) == []
        closed = d.update(60 + s.close_grace_seconds, {})
        assert [c.change for c in closed] == [Change.CLOSED]
        assert closed[0].event.status == EventStatus.CLOSED

    def test_single_blip_never_confirms(self, s):
        d = EventDetector(s, EventKind.JAMMING)
        d.update(0, {self.cell: _stat(self.cell, 20, 8)})
        assert d.update(30 + s.close_grace_seconds, {}) == []
        assert not d.events

    def test_hysteresis_keeps_event_open_between_thresholds(self, s):
        d = EventDetector(s, EventKind.JAMMING)
        d.update(0, {self.cell: _stat(self.cell, 20, 8)})
        d.update(30, {self.cell: _stat(self.cell, 20, 8)})
        mid = {self.cell: _stat(self.cell, 20, 3)}  # 10% -> between close (5) and open (10)
        mid_low = {self.cell: _stat(self.cell, 30, 3)}  # ~6.7%
        assert d.update(60, mid)[0].change == Change.UPDATED
        assert d.update(90, mid_low)[0].change == Change.UPDATED
        assert d.active()

    def test_sparse_cells_do_not_open(self, s):
        d = EventDetector(s, EventKind.JAMMING)
        sparse = {self.cell: _stat(self.cell, 2, 2)}
        d.update(0, sparse)
        assert d.update(30, sparse) == []

    def test_neighbors_merge_into_one_event(self, s):
        neighbor = next(c for c in h3.grid_ring(self.cell, 1))
        stats = {self.cell: _stat(self.cell, 20, 8), neighbor: _stat(neighbor, 20, 8)}
        d = EventDetector(s, EventKind.JAMMING)
        d.update(0, stats)
        changes = d.update(30, stats)
        assert len(changes) == 1
        assert changes[0].event.cells == {self.cell, neighbor}

    def test_connected_components(self):
        far = h3.latlng_to_cell(40.0, -100.0, 4)
        comps = connected_components([self.cell, far], 1)
        assert len(comps) == 2


def test_parse_adsblol_payload_with_ms_clock():
    payload = {
        "now": 1_800_000_000_000,
        "ac": [
            {
                "hex": "ABC123",
                "type": "adsb_icao",
                "lat": 55,
                "lon": 20,
                "alt_baro": 37000,
                "nic": 8,
                "nac_p": 11,
                "seen_pos": 1.5,
                "flight": "BTI762  ",
            },
            {"hex": "def456", "type": "adsb_icao", "alt_baro": "ground", "lat": 54, "lon": 19},
            {"hex": "nopos"},
        ],
    }
    out = parse_response(payload, "adsb.lol")
    assert len(out) == 2
    assert out[0].hex == "abc123" and out[0].ts == 1_799_999_998.5 and out[0].flight == "BTI762"
    assert out[1].on_ground and out[1].alt_baro is None


def test_parse_adsbfi_payload_with_seconds_clock():
    payload = {
        "now": 1_800_000_000.0,
        "aircraft": [
            {
                "hex": "4cadf0",
                "type": "adsb_icao",
                "lat": 55.5,
                "lon": 12.8,
                "alt_baro": 5800,
                "nic": 8,
                "nac_p": 11,
                "seen_pos": 0.5,
                "gpsOkBefore": 1_799_999_000.0,
            },
        ],
    }
    (o,) = parse_response(payload, "adsb.fi")
    assert o.ts == 1_799_999_999.5
    assert o.gps_ok_before == 1_799_999_000.0
    assert o.source == "adsb.fi"


class TestEndToEnd:
    def test_synthetic_jammer_detected_without_false_alarms(self, s):
        sc = generate(seed=3)
        result = replay(sc.observations, s, end=sc.end)
        truth = [GroundTruth(e.kind, e.lat, e.lon, e.radius_nm, e.start, e.end) for e in sc.emitters]
        sc_score = score(result.events, truth, sc.end - sc.start)
        assert sc_score.detection_rate == 1.0
        assert sc_score.false_alarms == 0
        assert sc_score.median_delay_s < 15 * 60

    def test_quiet_traffic_produces_no_events(self, s):
        sc = generate(seed=5, emitters=[])
        result = replay(sc.observations, s, end=sc.end)
        assert result.events == []

    def test_spoofer_detected(self, s):
        start = 1_800_000_000.0
        spoofer = Emitter(EventKind.SPOOFING, 55.3, 20.5, 60, start + 3600, start + 2 * 3600, 56.9, 24.1)
        sc = generate(seed=11, emitters=[spoofer], start=start)
        result = replay(sc.observations, s, end=sc.end)
        kinds = {e.kind for e in result.events}
        assert EventKind.SPOOFING in kinds
        truth = [GroundTruth(EventKind.SPOOFING, 55.3, 20.5, 60, spoofer.start, spoofer.end)]
        assert (
            score([e for e in result.events if e.kind == EventKind.SPOOFING], truth, 4 * 3600).detection_rate
            == 1.0
        )
