import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, duration, severityColor, timeAgo, type Cell, type LiveEvent, type Stats, type StoredEvent } from '../api'
import HexMap from '../HexMap'
import { useLive } from '../useLive'
import { useNow } from '../useNow'

function EventCard({ e, onFocus }: { e: LiveEvent; onFocus: () => void }) {
  const since = e.confirmed_at ?? e.opened_at
  const now = useNow()
  return (
    <button className="event-card" onClick={onFocus}>
      <div className="event-card-top">
        <span className="badge" style={{ background: severityColor[e.severity] }}>{e.severity}</span>
        <span className={`kind kind-${e.kind}`}>{e.kind}</span>
        <span className="muted">{timeAgo(since)}</span>
      </div>
      <div className="event-region">{e.region ?? 'Unnamed area'}</div>
      <div className="event-metrics">
        <span><b>{e.current_pct_bad.toFixed(0)}%</b> degraded</span>
        <span><b>{e.affected_aircraft}</b> aircraft</span>
        <span><b>{e.cells.length}</b> cells</span>
        <span>{duration(since, now)}</span>
      </div>
    </button>
  )
}

export default function MapPage() {
  const { frame, status, setBBox } = useLive()
  const [stats, setStats] = useState<Stats | null>(null)
  const [recent, setRecent] = useState<StoredEvent[]>([])
  const [hover, setHover] = useState<Cell | null>(null)
  const [focus, setFocus] = useState<{ center: [number, number]; key: string } | null>(null)
  const navigate = useNavigate()

  useEffect(() => {
    const load = () => {
      api<Stats>('/stats').then(setStats).catch(() => {})
      api<StoredEvent[]>('/events?status=closed&limit=8').then(setRecent).catch(() => {})
    }
    load()
    const t = setInterval(load, 30_000)
    return () => clearInterval(t)
  }, [])

  const events = useMemo(() => frame?.events ?? [], [frame])
  const cells = useMemo(() => frame?.cells ?? [], [frame])
  const degraded = useMemo(() => cells.reduce((n, c) => n + c.bad, 0), [cells])

  return (
    <div className="map-page">
      <aside className="sidebar">
        <section className="stat-grid">
          <div><span className="stat">{frame?.stats.tracked_aircraft?.toLocaleString() ?? '—'}</span><span className="label">aircraft tracked</span></div>
          <div><span className="stat">{stats ? stats.observations_per_second.toFixed(0) : '—'}</span><span className="label">observations / s</span></div>
          <div><span className="stat">{degraded}</span><span className="label">degraded in view</span></div>
          <div><span className="stat">{stats?.events_24h ?? '—'}</span><span className="label">events (24h)</span></div>
        </section>
        <div className={`live-status ${status}`}>
          <span className="dot" /> {status === 'live' ? `Live · updated ${timeAgo(frame?.at ?? null)}` : status}
        </div>

        <h2>Active events <span className="count">{events.length}</span></h2>
        {events.length === 0 && <p className="muted small">No active interference events in monitored regions.</p>}
        {events.map((e) => (
          <EventCard key={e.id} e={e} onFocus={() => e.centroid && setFocus({ center: e.centroid, key: e.id + Date.now() })} />
        ))}

        <h2>Recently ended</h2>
        {recent.length === 0 && <p className="muted small">None yet.</p>}
        <ul className="recent">
          {recent.map((e) => (
            <li key={e.id}>
              <Link to={`/events/${e.id}`}>
                <span className="dot-sev" style={{ background: severityColor[e.severity] }} />
                {e.region ?? 'Unnamed area'} <span className="muted">· {e.kind} · peak {e.peak_pct_bad.toFixed(0)}%</span>
              </Link>
            </li>
          ))}
        </ul>
      </aside>

      <main className="map-wrap">
        <HexMap
          cells={cells}
          events={events}
          focus={focus}
          onBounds={setBBox}
          onHover={setHover}
          onSelectEvent={(id) => navigate(`/events/${id}`)}
        />
        <div className="legend">
          <div><i style={{ background: '#f85149' }} /> &gt;10% aircraft degraded</div>
          <div><i style={{ background: '#d29922' }} /> 2–10%</div>
          <div><i style={{ background: '#2ea043' }} /> &lt;2%</div>
          <div><i style={{ background: '#8b949e55' }} /> too few aircraft</div>
          <div><i className="outline" /> suspected spoofing</div>
        </div>
        {hover && (
          <div className="hover-card">
            <b>{hover.pct_bad.toFixed(1)}%</b> degraded · {hover.bad}/{hover.total} aircraft
            {hover.spoofed > 0 && <> · {hover.spoofed} position jumps</>}
          </div>
        )}
      </main>
    </div>
  )
}
