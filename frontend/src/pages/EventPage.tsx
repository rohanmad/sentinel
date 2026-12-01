import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Area, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import {
  api,
  duration,
  formatCoords,
  severityColor,
  timeAgo,
  type BBox,
  type Cell,
  type EventAircraft,
  type SpoofJump,
  type StoredEvent,
  type TrackPoint,
} from '../api'
import HexMap, { type MapLine, type MapPoint } from '../HexMap'
import { useNow } from '../useNow'

type RGBA = [number, number, number, number]
const RED: RGBA = [248, 81, 73, 235]
const BLUE: RGBA = [88, 166, 255, 235]
const GREY: RGBA = [139, 148, 158, 140]
const PURPLE: RGBA = [188, 140, 255, 235]
const WHITE: RGBA = [255, 255, 255, 255]

const fmtTime = (iso: string) =>
  new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })

function footprintBBox(fp: GeoJSON.MultiPolygon | null, centroid: [number, number] | null): BBox {
  const pts = fp ? fp.coordinates.flatMap((poly) => poly.flatMap((ring) => ring)) : []
  if (pts.length === 0) {
    const [lon, lat] = centroid ?? [20, 50]
    return [lon - 2, lat - 2, lon + 2, lat + 2]
  }
  const lons = pts.map((p) => p[0])
  const lats = pts.map((p) => p[1])
  return [Math.min(...lons) - 0.3, Math.min(...lats) - 0.3, Math.max(...lons) + 0.3, Math.max(...lats) + 0.3]
}

/** Degraded share is only meaningful for witnessed positions (vote 2 = degraded, 1 = good, 0 = not counted). */
function voteColor(vote: number): RGBA {
  return vote === 2 ? RED : vote === 1 ? BLUE : GREY
}

function trackOverlay(track: TrackPoint[]): { lines: MapLine[]; points: MapPoint[] } {
  const lines: MapLine[] = []
  for (let i = 1; i < track.length; i++) {
    const a = track[i - 1]
    const b = track[i]
    // Don't connect across long gaps (the aircraft left coverage or the receiver dropped out).
    if (Date.parse(b.time) - Date.parse(a.time) > 5 * 60_000) continue
    lines.push({ id: `t-${i}`, from: [a.lon, a.lat], to: [b.lon, b.lat], color: voteColor(b.vote), width: 4 })
  }
  const points: MapPoint[] = []
  const firstDegraded = track.find((p) => p.vote === 2)
  if (firstDegraded) points.push({ id: 'gps-lost', position: [firstDegraded.lon, firstDegraded.lat], color: RED, radius: 7 })
  if (track.length > 0) {
    const last = track[track.length - 1]
    points.push({ id: 'last', position: [last.lon, last.lat], color: WHITE, radius: 5 })
  }
  return { lines, points }
}

function jumpOverlay(jumps: SpoofJump[]): { lines: MapLine[]; points: MapPoint[] } {
  const lines = jumps.map((j, i) => ({
    id: `j-${i}`,
    from: [j.from_lon, j.from_lat] as [number, number],
    to: [j.to_lon, j.to_lat] as [number, number],
    color: PURPLE,
    width: 3,
  }))
  const points = jumps.flatMap((j, i) => [
    { id: `jf-${i}`, position: [j.from_lon, j.from_lat] as [number, number], color: PURPLE, radius: 4 },
    { id: `jt-${i}`, position: [j.to_lon, j.to_lat] as [number, number], color: PURPLE, radius: 4 },
  ])
  return { lines, points }
}

function integrityLabel(a: EventAircraft): string {
  if (a.pos_type !== 'adsb_icao' && a.pos_type !== 'adsr_icao') {
    return a.degraded_reports > 0 ? 'Ground-computed · feed says GPS lost' : 'Ground-computed · no integrity rating'
  }
  if (a.nic == null) return '—'
  return `NIC ${a.nic} · NACp ${a.nac_p ?? '—'}`
}

export default function EventPage() {
  const { id } = useParams()
  const [event, setEvent] = useState<StoredEvent | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [cells, setCells] = useState<Cell[]>([])
  const [aircraft, setAircraft] = useState<EventAircraft[] | null>(null)
  const [jumps, setJumps] = useState<SpoofJump[]>([])
  const [selectedHex, setSelectedHex] = useState<string | null>(null)
  const [track, setTrack] = useState<TrackPoint[]>([])
  const [focus, setFocus] = useState<{ center: [number, number]; zoom?: number; key: string } | null>(null)
  const now = useNow()

  useEffect(() => {
    let stop = false
    const load = () =>
      api<StoredEvent>(`/events/${id}`)
        .then((e) => !stop && setEvent(e))
        .catch((err) => !stop && setError(err.message))
    load()
    const t = setInterval(load, 30_000)
    return () => {
      stop = true
      clearInterval(t)
    }
  }, [id])

  useEffect(() => {
    const load = () => {
      api<EventAircraft[]>(`/events/${id}/aircraft`).then(setAircraft).catch(() => setAircraft([]))
      api<SpoofJump[]>(`/events/${id}/spoofs`).then(setJumps).catch(() => {})
    }
    load()
    const t = setInterval(load, 30_000)
    return () => clearInterval(t)
  }, [id])

  const box = useMemo(
    () => (event ? footprintBBox(event.footprint, event.centroid) : null),
    [event],
  )

  // Real per-zone values: live for active events, the snapshot at closing time for ended ones.
  useEffect(() => {
    if (!event || !box) return
    const at = event.status === 'closed' && event.closed_at ? `&at=${encodeURIComponent(event.closed_at)}` : ''
    api<{ cells: Cell[] }>(`/cells?bbox=${box.join(',')}${at}`)
      .then((r) => setCells(r.cells))
      .catch(() => {})
  }, [event, box])

  const overlay = useMemo(() => {
    const t = trackOverlay(track)
    const j = jumpOverlay(jumps)
    return { lines: [...t.lines, ...j.lines], points: [...t.points, ...j.points] }
  }, [track, jumps])

  const timeline = useMemo(
    () => (event?.timeline ?? []).map((p) => ({ ...p, label: new Date(p.time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) })),
    [event],
  )

  if (error) return <div className="page"><p>Could not load event: {error}</p><Link to="/">Back to map</Link></div>
  if (!event) return <div className="page"><p className="muted">Loading…</p></div>

  const start = event.confirmed_at ?? event.opened_at
  const end = event.closed_at
  const share = `${location.origin}/events/${event.id}`
  const degradedCount = aircraft?.filter((a) => a.degraded_reports > 0).length ?? 0

  const selectAircraft = (hex: string) => {
    if (selectedHex === hex) {
      setSelectedHex(null)
      setTrack([])
      return
    }
    setSelectedHex(hex)
    setTrack([])
    const minutes = Math.min(1440, Math.ceil((now - Date.parse(event.opened_at) / 1000) / 60) + 15)
    api<TrackPoint[]>(`/aircraft/${hex}/track?minutes=${Math.max(30, minutes)}`)
      .then((pts) => {
        setTrack(pts)
        const mid = pts[Math.floor(pts.length / 2)]
        if (mid) setFocus({ center: [mid.lon, mid.lat], zoom: 6.5, key: `${hex}-${Date.now()}` })
      })
      .catch(() => setTrack([]))
  }

  return (
    <div className="page event-page">
      <Link to="/" className="muted small">← Live map</Link>
      <header className="event-header">
        <span className="badge" style={{ background: severityColor[event.severity] }}>{event.severity}</span>
        <span className={`kind kind-${event.kind}`}>{event.kind}</span>
        <span className={`status status-${event.status}`}>{event.status}</span>
        <h1>{event.region ?? 'Unnamed area'}</h1>
        {event.centroid && <span className="muted small">{formatCoords(event.centroid)}</span>}
      </header>
      <div className="facts">
        <div><span className="label">Detected</span>{fmtTime(start)}</div>
        <div><span className="label">{end ? 'Ended' : 'Ongoing for'}</span>{end ? fmtTime(end) : duration(Date.parse(start) / 1000, now)}</div>
        {end && <div><span className="label">Duration</span>{duration(Date.parse(start) / 1000, Date.parse(end) / 1000)}</div>}
        <div><span className="label">Peak degraded</span>{event.peak_pct_bad.toFixed(1)}%</div>
        <div><span className="label">Aircraft affected</span>{event.affected_aircraft}</div>
        <div><span className="label">Footprint</span>{event.cells.length} {event.cells.length === 1 ? 'zone' : 'zones'}</div>
      </div>

      <div className="event-body">
        <div>
          <div className="event-map">
            <HexMap
              cells={cells}
              highlight={event.cells}
              initialView={{ center: event.centroid ?? [20, 50], zoom: 5.5 }}
              focus={focus}
              lines={overlay.lines}
              points={overlay.points}
            />
            <div className="legend">
              <div className="legend-title">On this map</div>
              <div><i style={{ background: '#f85149' }} /> Zone with &gt;10% degraded now</div>
              <div><i className="outline-white" /> Part of this event</div>
              {selectedHex && <div><i style={{ background: '#f85149' }} /> Flight path: GPS degraded</div>}
              {selectedHex && <div><i style={{ background: '#58a6ff' }} /> Flight path: GPS good</div>}
              {jumps.length > 0 && <div><i className="outline" /> Position jump (suspected spoofing)</div>}
            </div>
          </div>
          <p className="muted small map-caption">
            {selectedHex
              ? 'Showing the selected flight in this window. Red marks where its GPS integrity first dropped.'
              : 'Select an aircraft below to draw its flight path on the map.'}
          </p>
        </div>

        <div className="event-chart">
          <h2>What happened</h2>
          <ol className="milestones">
            <li><span className="ms-dot" /><div><span className="label">Opened</span>{fmtTime(event.opened_at)}</div></li>
            <li>
              <span className="ms-dot" />
              <div>
                <span className="label">Confirmed</span>
                {event.confirmed_at ? fmtTime(event.confirmed_at) : 'Not yet'}
                <span className="muted small"> · two consecutive 30 s updates above 10%</span>
              </div>
            </li>
            <li><span className="ms-dot" /><div><span className="label">Last update</span>{fmtTime(event.updated_at)}</div></li>
            <li>
              <span className="ms-dot" />
              <div>
                <span className="label">Closed</span>
                {event.closed_at ? fmtTime(event.closed_at) : 'Still active'}
              </div>
            </li>
          </ol>
          {event.merged_into && (
            <p className="muted small">
              This event was merged into <Link to={`/events/${event.merged_into}`}>another event</Link> because its zones
              touched.
            </p>
          )}

          <h2>Degradation over time</h2>
          {timeline.length < 2 ? (
            <p className="muted small">Not enough snapshots yet.</p>
          ) : (
            <>
              <div className="chart-legend">
                <span><i style={{ background: '#f85149' }} /> % aircraft degraded (left)</span>
                <span><i style={{ background: '#58a6ff' }} /> aircraft affected (right)</span>
              </div>
              <ResponsiveContainer width="100%" height={220}>
                <ComposedChart data={timeline}>
                  <CartesianGrid stroke="#30363d" vertical={false} />
                  <XAxis dataKey="label" stroke="#8b949e" fontSize={11} minTickGap={30} />
                  <YAxis yAxisId="pct" stroke="#8b949e" fontSize={11} unit="%" />
                  <YAxis yAxisId="n" orientation="right" stroke="#8b949e" fontSize={11} />
                  <Tooltip contentStyle={{ background: '#161b22', border: '1px solid #30363d' }} />
                  <Area yAxisId="pct" dataKey="pct_bad" name="% degraded" stroke="#f85149" fill="#f8514933" />
                  <Line yAxisId="n" dataKey="affected" name="aircraft affected" stroke="#58a6ff" dot={false} />
                </ComposedChart>
              </ResponsiveContainer>
            </>
          )}
          <p className="muted small">
            Low navigation integrity (NIC/NACp) is reported by aircraft; it indicates <i>suspected</i> interference, not a
            confirmed jammer. Avionics faults can produce similar readings.
          </p>
          <div className="share">
            <input readOnly value={share} onFocus={(e) => e.target.select()} />
            <button
              type="button"
              onClick={() => {
                navigator.clipboard.writeText(share)
                setCopied(true)
                setTimeout(() => setCopied(false), 1800)
              }}
            >
              {copied ? 'Copied' : 'Copy link'}
            </button>
          </div>
        </div>
      </div>

      <section className="card detail-card">
        <h2>Aircraft in this event</h2>
        <p className="muted small">
          Every aircraft seen inside this event&apos;s zones while it was active, most degraded first.{' '}
          {aircraft && aircraft.length > 0 && (degradedCount > 0
            ? `${degradedCount} of ${aircraft.length} reported degraded GPS.`
            : 'None reported degraded GPS.')}{' '}
          NIC and NACp are the aircraft&apos;s own integrity ratings (higher is
          more trustworthy). Ground-computed positions (MLAT) always show NIC 0, so they only count as degraded when the feed
          flags GPS as lost.
        </p>
        {aircraft === null && <p className="muted small">Loading…</p>}
        {aircraft && aircraft.length === 0 && (
          <p className="muted small">No aircraft were recorded in these zones during the event window.</p>
        )}
        {aircraft && aircraft.length > 0 && (
          <div className="table-scroll">
            <table className="aircraft-table">
              <thead>
                <tr>
                  <th>Aircraft</th>
                  <th>Altitude</th>
                  <th>GPS integrity</th>
                  <th>Degraded reports</th>
                  <th>Last seen</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {aircraft.map((a) => (
                  <tr key={a.hex} className={a.hex === selectedHex ? 'selected' : ''}>
                    <td>
                      <b>{a.flight?.trim() || 'No callsign'}</b> <span className="muted small">{a.hex}</span>
                    </td>
                    <td>{a.alt_baro != null ? `${a.alt_baro.toLocaleString()} ft` : '—'}</td>
                    <td>{integrityLabel(a)}</td>
                    <td>
                      {a.degraded_reports > 0 ? (
                        <span className="kind kind-jamming">{a.degraded_reports} degraded</span>
                      ) : (
                        <span className="muted">none</span>
                      )}
                    </td>
                    <td className="muted">{timeAgo(Date.parse(a.last_seen) / 1000)}</td>
                    <td>
                      <button type="button" className="link" onClick={() => selectAircraft(a.hex)}>
                        {a.hex === selectedHex ? 'Hide path' : 'Show path'}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {jumps.length > 0 && (
        <section className="card detail-card">
          <h2>Position jumps</h2>
          <p className="muted small">
            Each line on the map joins two positions one aircraft reported in consecutive updates, too far apart to be
            physically possible (over 1,200 knots). One end is the real position and the other is the spoofed one.
          </p>
          <div className="table-scroll">
            <table className="aircraft-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Aircraft</th>
                  <th>Jump</th>
                  <th>Implied speed</th>
                </tr>
              </thead>
              <tbody>
                {jumps.map((j, i) => (
                  <tr key={`${j.hex}-${i}`}>
                    <td className="muted">{fmtTime(j.time)}</td>
                    <td>{j.hex}</td>
                    <td>{j.jump_nm.toFixed(0)} nm</td>
                    <td>{Math.round(j.implied_speed_kt).toLocaleString()} kt</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  )
}
