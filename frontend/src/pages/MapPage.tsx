import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  api,
  duration,
  formatCoords,
  severityColor,
  timeAgo,
  type Cell,
  type LiveEvent,
  type Region,
  type Stats,
  type StoredEvent,
} from '../api'
import HexMap, { type HoverInfo } from '../HexMap'
import { useLive } from '../useLive'
import { useNow } from '../useNow'

const INTRO_KEY = 'sentinel.hideIntro'

const VIEW_PRESETS: { label: string; center: [number, number]; zoom: number }[] = [
  { label: 'Europe', center: [22, 52], zoom: 3.7 },
  { label: 'Middle East', center: [44, 29.5], zoom: 4.3 },
  { label: 'US Ranges', center: [-112.5, 34.5], zoom: 5.0 },
  { label: 'All regions', center: [10, 38], zoom: 1.8 },
]

function cellSummary(c: Cell): { label: string; tone: 'bad' | 'warn' | 'good' | 'muted'; reason: string } {
  if (c.total < 3) {
    return {
      label: 'Not enough traffic',
      tone: 'muted',
      reason: 'Needs at least 3 aircraft in the last 30 minutes before scoring this zone.',
    }
  }
  if (c.pct_bad > 10) {
    return {
      label: 'High GPS degradation',
      tone: 'bad',
      reason: 'Above the 10% event threshold; needs 2 consecutive 30s updates and at least 2 degraded aircraft to confirm an event.',
    }
  }
  if (c.pct_bad >= 2) {
    return {
      label: 'Elevated GPS degradation',
      tone: 'warn',
      reason: 'Some aircraft reported low GPS integrity, below the 10% threshold required to open an event.',
    }
  }
  return {
    label: 'Normal GPS',
    tone: 'good',
    reason: 'Aircraft in this zone are reporting normal navigation integrity.',
  }
}

function EventCard({
  e,
  selected,
  showCoords,
  onSelect,
}: {
  e: LiveEvent
  selected: boolean
  showCoords: boolean
  onSelect: () => void
}) {
  const since = e.confirmed_at ?? e.opened_at
  const now = useNow()
  return (
    <div
      className={`event-card ${selected ? 'selected' : ''}`}
      role="button"
      tabIndex={0}
      onClick={onSelect}
      onKeyDown={(ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault()
          onSelect()
        }
      }}
    >
      <div className="event-card-top">
        <span className="badge" style={{ background: severityColor[e.severity] }}>{e.severity}</span>
        <span className={`kind kind-${e.kind}`}>{e.kind}</span>
        <span className="muted">{timeAgo(since)}</span>
      </div>
      <div className="event-region">
        {e.region ?? 'Unnamed area'}
        {showCoords && e.centroid && <span className="coords">{formatCoords(e.centroid)}</span>}
      </div>
      <div className="event-metrics">
        <span><b>{e.current_pct_bad.toFixed(0)}%</b> degraded</span>
        <span><b>{e.affected_aircraft}</b> aircraft</span>
        <span><b>{e.cells.length}</b> {e.cells.length === 1 ? 'zone' : 'zones'}</span>
        <span>{duration(since, now)}</span>
      </div>
    </div>
  )
}

export default function MapPage() {
  const { frame, status, setBBox } = useLive()
  const [stats, setStats] = useState<Stats | null>(null)
  const [regions, setRegions] = useState<Region[]>([])
  const [recent, setRecent] = useState<StoredEvent[]>([])
  const [hover, setHover] = useState<HoverInfo | null>(null)
  const [focus, setFocus] = useState<{ center: [number, number]; zoom?: number; key: string } | null>(null)
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null)
  const [selectedCellId, setSelectedCellId] = useState<string | null>(null)
  const [showRegions, setShowRegions] = useState(true)
  const [showIntro, setShowIntro] = useState(() => localStorage.getItem(INTRO_KEY) !== '1')
  const mapWrapRef = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  const now = useNow()

  useEffect(() => {
    api<Region[]>('/regions').then(setRegions).catch(() => {})
    const load = () => {
      api<Stats>('/stats').then(setStats).catch(() => {})
      api<StoredEvent[]>('/events?status=closed&limit=8').then(setRecent).catch(() => {})
    }
    load()
    const t = setInterval(load, 30_000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSelectedEventId(null)
        setSelectedCellId(null)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const events = useMemo(() => frame?.events ?? [], [frame])
  const cells = useMemo(() => frame?.cells ?? [], [frame])
  const degraded = useMemo(() => cells.reduce((n, c) => n + c.bad, 0), [cells])

  const duplicateRegions = useMemo(() => {
    const counts = new Map<string, number>()
    for (const e of events) {
      if (e.region) counts.set(e.region, (counts.get(e.region) ?? 0) + 1)
    }
    return new Set([...counts.entries()].filter(([, n]) => n > 1).map(([r]) => r))
  }, [events])

  const selectedEvent = useMemo(
    () => (selectedEventId ? events.find((e) => e.id === selectedEventId) ?? null : null),
    [events, selectedEventId],
  )
  const selectedCell = useMemo(
    () => (selectedCellId ? cells.find((c) => c.cell === selectedCellId) ?? null : null),
    [cells, selectedCellId],
  )

  const toggleIntro = (open: boolean) => {
    setShowIntro(open)
    if (open) localStorage.removeItem(INTRO_KEY)
    else localStorage.setItem(INTRO_KEY, '1')
  }

  const selectEvent = (e: LiveEvent, fly = true) => {
    setSelectedCellId(null)
    setSelectedEventId(e.id)
    if (fly && e.centroid) {
      setFocus({ center: e.centroid, zoom: 5.5, key: `${e.id}-${Date.now()}` })
    }
  }

  const selectCell = (c: Cell) => {
    setSelectedEventId(null)
    setSelectedCellId(c.cell)
  }

  const clearSelection = () => {
    setSelectedEventId(null)
    setSelectedCellId(null)
  }

  const handleHover = (info: HoverInfo | null) => {
    if (!info) {
      setHover(null)
      return
    }
    const rect = mapWrapRef.current?.getBoundingClientRect()
    const maxX = rect ? rect.width - 280 : 900
    const maxY = rect ? rect.height - 140 : 600
    setHover({
      ...info,
      x: Math.max(12, Math.min(info.x + 16, maxX)),
      y: Math.max(56, Math.min(info.y + 16, maxY)),
    })
  }

  return (
    <div className="map-page">
      <aside className="sidebar">
        {showIntro && (
          <section className="intro-card">
            <div className="intro-head">
              <strong>What you&apos;re looking at</strong>
              <button
                type="button"
                className="icon-btn"
                aria-label="Hide guide"
                onClick={() => toggleIntro(false)}
              >
                ×
              </button>
            </div>
            <p>
              Aircraft broadcast how much they trust their GPS. Each hexagon shows a ~1,800 km² zone over the
              last 30 minutes. <b>Red</b> zones have widespread GPS loss; <b>pins</b> mark active events.
            </p>
            <p className="intro-hint">
              Blue circles show the 12 monitored regions (blank areas are unmonitored). Click any event or
              hexagon to inspect it.
            </p>
          </section>
        )}

        <section className="stat-grid">
          <div title="Distinct aircraft seen in the last 30 minutes across all monitored regions">
            <span className="stat">{frame?.stats.tracked_aircraft?.toLocaleString() ?? '—'}</span>
            <span className="label">aircraft tracked</span>
          </div>
          <div title="Aircraft position reports ingested per second over the last 5 minutes">
            <span className="stat">{stats ? stats.observations_per_second.toFixed(0) : '—'}</span>
            <span className="label">reports / s</span>
          </div>
          <div title="Aircraft reporting degraded GPS in hexagons currently visible on the map">
            <span className="stat">{degraded}</span>
            <span className="label">degraded in view</span>
          </div>
          <div title="Confirmed interference events opened in the last 24 hours">
            <span className="stat">{stats?.events_24h ?? '—'}</span>
            <span className="label">events (24h)</span>
          </div>
        </section>

        <div className="status-row">
          <div className={`live-status ${status}`}>
            <span className="dot" /> {status === 'live' ? `Live · updated ${timeAgo(frame?.at ?? null)}` : status}
          </div>
          {!showIntro && (
            <button type="button" className="help-pill" onClick={() => toggleIntro(true)}>
              ? Guide
            </button>
          )}
        </div>

        <h2>Active events <span className="count">{events.length}</span></h2>
        {events.length === 0 && <p className="muted small">No active interference events in monitored regions.</p>}
        {events.map((e) => (
          <EventCard
            key={e.id}
            e={e}
            selected={e.id === selectedEventId}
            showCoords={Boolean(e.region && duplicateRegions.has(e.region))}
            onSelect={() => selectEvent(e, true)}
          />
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

      <main className="map-wrap" ref={mapWrapRef}>
        <HexMap
          cells={cells}
          events={events}
          regions={regions}
          showRegions={showRegions}
          selectedEventId={selectedEventId}
          selectedCellId={selectedCellId}
          focus={focus}
          onBounds={setBBox}
          onHover={handleHover}
          onSelectEvent={(e) => selectEvent(e, false)}
          onSelectCell={selectCell}
          onClearSelection={clearSelection}
        />

        <div className="jump-bar" aria-label="Jump to region">
          <span className="jump-label">Jump to:</span>
          {VIEW_PRESETS.map((p) => (
            <button
              key={p.label}
              type="button"
              className="jump-btn"
              onClick={() => setFocus({ center: p.center, zoom: p.zoom, key: `${p.label}-${Date.now()}` })}
            >
              {p.label}
            </button>
          ))}
        </div>

        <div className="legend">
          <div className="legend-title">GPS integrity (30-min window)</div>
          <div><i style={{ background: '#f85149' }} /> &gt;10% degraded · likely jamming</div>
          <div><i style={{ background: '#d29922' }} /> 2–10% degraded · elevated</div>
          <div><i style={{ background: '#2ea043' }} /> &lt;2% degraded · normal</div>
          <div><i style={{ background: '#8b949e66' }} /> &lt;3 aircraft · too few to score</div>
          <div><i className="outline" /> Position jumps · suspected spoofing</div>
          <div><i className="pin" /> Active event · click to inspect</div>
          <label className="legend-toggle">
            <input type="checkbox" checked={showRegions} onChange={(e) => setShowRegions(e.target.checked)} />
            <span>Monitored regions ({regions.length || 12})</span>
          </label>
        </div>

        {hover && (
          <div className="hover-tooltip" style={{ left: hover.x, top: hover.y }}>
            {hover.kind === 'event' ? (
              <>
                <div className="tt-head">
                  <span className="badge" style={{ background: severityColor[hover.event.severity] }}>
                    {hover.event.severity}
                  </span>
                  <span className={`kind kind-${hover.event.kind}`}>{hover.event.kind}</span>
                  <b>{hover.event.region ?? 'Unnamed area'}</b>
                </div>
                <div className="tt-body">
                  <b>{hover.event.current_pct_bad.toFixed(0)}%</b> degraded · {hover.event.affected_aircraft} aircraft ·{' '}
                  {hover.event.cells.length} {hover.event.cells.length === 1 ? 'zone' : 'zones'}
                </div>
                <div className="tt-hint">Click to inspect event</div>
              </>
            ) : (
              (() => {
                const info = cellSummary(hover.cell)
                return (
                  <>
                    <div className="tt-head">
                      <span className={`tt-dot tt-${info.tone}`} />
                      <b>{info.label}</b>
                    </div>
                    <div className="tt-body">
                      {hover.cell.total < 3 ? (
                        <>Only {hover.cell.total} {hover.cell.total === 1 ? 'aircraft' : 'aircraft'} seen (30 min)</>
                      ) : (
                        <>
                          <b>{hover.cell.bad} of {hover.cell.total}</b> aircraft degraded ({hover.cell.pct_bad.toFixed(1)}%)
                        </>
                      )}
                      {hover.cell.spoofed > 0 && (
                        <div className="tt-spoof">{hover.cell.spoofed} position jumps (suspected spoofing)</div>
                      )}
                    </div>
                    <div className="tt-hint">
                      {hover.event
                        ? `Part of ${hover.event.region ?? 'active'} ${hover.event.kind} · Click to inspect`
                        : 'Click to inspect zone'}
                    </div>
                  </>
                )
              })()
            )}
          </div>
        )}

        {selectedEvent && (
          <aside className="inspector" aria-label="Selected event details">
            <div className="inspector-head">
              <div className="event-card-top">
                <span className="badge" style={{ background: severityColor[selectedEvent.severity] }}>
                  {selectedEvent.severity}
                </span>
                <span className={`kind kind-${selectedEvent.kind}`}>{selectedEvent.kind}</span>
                <span className="status status-active">active</span>
              </div>
              <button type="button" className="icon-btn" aria-label="Close inspector" onClick={clearSelection}>
                ×
              </button>
            </div>
            <h3>{selectedEvent.region ?? 'Unnamed area'}</h3>
            {selectedEvent.centroid && (
              <div className="muted small">{formatCoords(selectedEvent.centroid)}</div>
            )}
            <p className="inspector-desc">
              {selectedEvent.kind === 'spoofing'
                ? `${selectedEvent.affected_aircraft} aircraft reported physically impossible position jumps (>1,200 kt) across ${selectedEvent.cells.length} ${selectedEvent.cells.length === 1 ? 'zone' : 'zones'} in the last 30 minutes.`
                : `${selectedEvent.affected_aircraft} aircraft reported degraded GPS navigation across ${selectedEvent.cells.length} ${selectedEvent.cells.length === 1 ? 'zone' : 'zones'} (~${(selectedEvent.cells.length * 1800).toLocaleString()} km²) in the last 30 minutes.`}
            </p>
            <div className="inspector-stats">
              <div><span className="label">Current</span><b>{selectedEvent.current_pct_bad.toFixed(0)}%</b></div>
              <div><span className="label">Peak</span><b>{selectedEvent.peak_pct_bad.toFixed(0)}%</b></div>
              <div><span className="label">Aircraft</span><b>{selectedEvent.affected_aircraft}</b></div>
              <div><span className="label">Ongoing</span><b>{duration(selectedEvent.confirmed_at ?? selectedEvent.opened_at, now)}</b></div>
            </div>
            <div className="inspector-actions">
              <button type="button" onClick={() => navigate(`/events/${selectedEvent.id}`)}>
                Open full timeline →
              </button>
              <Link to="/alerts" className="small">Set up alerts</Link>
            </div>
          </aside>
        )}

        {!selectedEvent && selectedCell && (
          (() => {
            const info = cellSummary(selectedCell)
            return (
              <aside className="inspector" aria-label="Selected zone details">
                <div className="inspector-head">
                  <div className="event-card-top">
                    <span className={`tt-dot tt-${info.tone}`} />
                    <b>{info.label}</b>
                  </div>
                  <button type="button" className="icon-btn" aria-label="Close inspector" onClick={clearSelection}>
                    ×
                  </button>
                </div>
                <p className="inspector-desc">
                  In this ~1,800 km² airspace hexagon over the last 30 minutes,{' '}
                  <b>{selectedCell.bad} of {selectedCell.total}</b> aircraft reported degraded GPS
                  {selectedCell.total >= 3 ? ` (${selectedCell.pct_bad.toFixed(1)}%)` : ''}.
                  {selectedCell.spoofed > 0 && ` ${selectedCell.spoofed} showed position jumps (suspected spoofing).`}
                </p>
                <p className="muted small" style={{ margin: 0 }}>{info.reason}</p>
              </aside>
            )
          })()
        )}
      </main>
    </div>
  )
}
