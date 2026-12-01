export type Severity = 'low' | 'medium' | 'high'
type EventKind = 'jamming' | 'spoofing'
export type BBox = [number, number, number, number]

export interface Cell {
  cell: string
  total: number
  bad: number
  pct_bad: number
  spoofed: number
}

export interface LiveEvent {
  id: string
  kind: EventKind
  status: 'active' | 'closed'
  severity: Severity
  region: string | null
  opened_at: number
  confirmed_at: number | null
  updated_at: number
  closed_at: number | null
  peak_pct_bad: number
  current_pct_bad: number
  max_affected: number
  affected_aircraft: number
  cells: string[]
  centroid: [number, number] | null
}

export interface StoredEvent extends Omit<LiveEvent, 'opened_at' | 'confirmed_at' | 'updated_at' | 'closed_at'> {
  opened_at: string
  confirmed_at: string | null
  updated_at: string
  closed_at: string | null
  footprint: GeoJSON.MultiPolygon | null
  merged_into: string | null
  timeline?: { time: string; cells: number; affected: number; pct_bad: number }[]
}

interface LiveStats {
  tracked_aircraft?: number
  cells?: number
  active_events?: number
  observations_last_tick?: number
}

export interface LiveFrame {
  type: 'snapshot' | 'tick'
  at: number | null
  resolution: number | null
  cells: Cell[]
  events: LiveEvent[]
  stats: LiveStats
}

export interface EventAircraft {
  hex: string
  flight: string | null
  alt_baro: number | null
  nic: number | null
  nac_p: number | null
  pos_type: string
  lat: number
  lon: number
  reports: number
  degraded_reports: number
  first_degraded: string | null
  last_seen: string
}

export interface SpoofJump {
  time: string
  hex: string
  from_lat: number
  from_lon: number
  to_lat: number
  to_lon: number
  implied_speed_kt: number
  jump_nm: number
}

export interface TrackPoint {
  time: string
  lat: number
  lon: number
  alt_baro: number | null
  nic: number | null
  nac_p: number | null
  pos_type: string
  vote: number
  flight: string | null
}

export interface Region {
  name: string
  lat: number
  lon: number
  radius_nm: number
}

export interface Stats {
  events_total: number
  events_active: number
  events_24h: number
  positions_total: number
  aircraft_1h: number
  observations_per_second: number
  collecting_since: string | null
}

const KEY_STORAGE = 'sentinel.apiKey'

export const apiKey = {
  get: () => localStorage.getItem(KEY_STORAGE),
  set: (k: string) => localStorage.setItem(KEY_STORAGE, k),
  clear: () => localStorage.removeItem(KEY_STORAGE),
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  const key = apiKey.get()
  if (key) headers.set('X-API-Key', key)
  if (init.body) headers.set('Content-Type', 'application/json')
  const res = await fetch(`/api${path}`, { ...init, headers })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail)
  }
  return res.status === 204 ? (undefined as T) : res.json()
}

export const severityColor: Record<Severity, string> = {
  low: '#2ea043',
  medium: '#d29922',
  high: '#f85149',
}

export function timeAgo(epochSeconds: number | null): string {
  if (!epochSeconds) return '—'
  const s = Math.max(0, Date.now() / 1000 - epochSeconds)
  if (s < 60) return `${Math.round(s)}s ago`
  if (s < 3600) return `${Math.round(s / 60)}m ago`
  if (s < 86400) return `${Math.round(s / 3600)}h ago`
  return `${Math.round(s / 86400)}d ago`
}

export function duration(fromS: number, toS: number): string {
  const m = Math.max(0, Math.round((toS - fromS) / 60))
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)}h ${m % 60}m`
}

export function formatCoords([lon, lat]: [number, number]): string {
  const ns = lat >= 0 ? 'N' : 'S'
  const ew = lon >= 0 ? 'E' : 'W'
  return `${Math.abs(lat).toFixed(1)}°${ns}, ${Math.abs(lon).toFixed(1)}°${ew}`
}
