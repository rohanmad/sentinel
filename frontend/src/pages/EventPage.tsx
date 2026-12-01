import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Area, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api, duration, severityColor, type Cell, type StoredEvent } from '../api'
import HexMap from '../HexMap'
import { useNow } from '../useNow'

const fmtTime = (iso: string) => new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })

export default function EventPage() {
  const { id } = useParams()
  const [event, setEvent] = useState<StoredEvent | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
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

  const cells: Cell[] = useMemo(
    () => (event?.cells ?? []).map((c) => ({ cell: c, total: 10, bad: 0, pct_bad: event?.peak_pct_bad ?? 0, spoofed: 0 })),
    [event],
  )
  const timeline = useMemo(
    () => (event?.timeline ?? []).map((p) => ({ ...p, label: new Date(p.time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) })),
    [event],
  )

  if (error) return <div className="page"><p>Could not load event: {error}</p><Link to="/">Back to map</Link></div>
  if (!event) return <div className="page"><p className="muted">Loading…</p></div>

  const start = event.confirmed_at ?? event.opened_at
  const end = event.closed_at
  const share = `${location.origin}/events/${event.id}`

  return (
    <div className="page event-page">
      <Link to="/" className="muted small">← Live map</Link>
      <header className="event-header">
        <span className="badge" style={{ background: severityColor[event.severity] }}>{event.severity}</span>
        <span className={`kind kind-${event.kind}`}>{event.kind}</span>
        <span className={`status status-${event.status}`}>{event.status}</span>
        <h1>{event.region ?? 'Unnamed area'}</h1>
      </header>
      <div className="facts">
        <div><span className="label">Detected</span>{fmtTime(start)}</div>
        <div><span className="label">{end ? 'Ended' : 'Ongoing for'}</span>{end ? fmtTime(end) : duration(Date.parse(start) / 1000, now)}</div>
        {end && <div><span className="label">Duration</span>{duration(Date.parse(start) / 1000, Date.parse(end) / 1000)}</div>}
        <div><span className="label">Peak degraded</span>{event.peak_pct_bad.toFixed(1)}%</div>
        <div><span className="label">Aircraft affected</span>{event.affected_aircraft}</div>
        <div><span className="label">Footprint</span>{event.cells.length} cells</div>
      </div>

      <div className="event-body">
        <div className="event-map">
          <HexMap
            cells={cells}
            highlight={event.cells}
            initialView={{ center: event.centroid ?? [20, 50], zoom: 5.5 }}
          />
        </div>
        <div className="event-chart">
          <h2>Timeline</h2>
          {timeline.length >= 2 && (
            <div className="chart-legend">
              <span><i style={{ background: '#f85149' }} /> % aircraft degraded (left)</span>
              <span><i style={{ background: '#58a6ff' }} /> aircraft affected (right)</span>
            </div>
          )}
          {timeline.length < 2 ? (
            <p className="muted small">Not enough snapshots yet.</p>
          ) : (
            <ResponsiveContainer width="100%" height={260}>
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
          )}
          <p className="muted small">
            Low navigation integrity (NIC/NACp) is reported by aircraft; it indicates <i>suspected</i> interference, not a confirmed
            jammer. Avionics faults can produce similar readings.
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
    </div>
  )
}
