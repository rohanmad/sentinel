// Read-path load test: map viewers polling cells/events and holding WebSocket feeds.
// Run: docker compose --profile loadtest run --rm k6
import http from 'k6/http'
import ws from 'k6/ws'
import { check, sleep } from 'k6'
import { Trend } from 'k6/metrics'

const BASE = __ENV.BASE_URL || 'http://api:8000'
const WS_BASE = BASE.replace(/^http/, 'ws')
const wsFirstFrame = new Trend('ws_first_frame_ms', true)

// Viewports users actually look at: the default Europe view and zoomed-in hotspots.
const VIEWS = [
  '-10,35,45,62',
  '13,50,30,60',
  '25,40,42,48',
  '30,28,40,37',
  '45,22,60,32',
  '-125,30,-105,42',
]

// PEAK_RPS=2000 turns this into a capacity test; the default models a busy day with headroom.
const PEAK = Number(__ENV.PEAK_RPS || 500)

export const options = {
  scenarios: {
    rest: {
      executor: 'ramping-arrival-rate',
      exec: 'rest',
      startRate: 50,
      timeUnit: '1s',
      preAllocatedVUs: 100,
      maxVUs: Math.max(400, PEAK),
      stages: [
        { target: PEAK * 0.4, duration: '30s' },
        { target: PEAK, duration: '1m' },
        { target: PEAK, duration: '1m' },
        { target: 0, duration: '15s' },
      ],
    },
    live: {
      executor: 'constant-vus',
      exec: 'live',
      vus: Number(__ENV.WS_CLIENTS || 200),
      duration: '3m',
    },
  },
  thresholds: {
    'http_req_failed{scenario:rest}': ['rate<0.01'],
    'http_req_duration{scenario:rest}': ['p(95)<150', 'p(99)<400'],
    ws_first_frame_ms: ['p(95)<1000'],
  },
}

// Requests come from a pool of 65k visitor IPs: per-IP rate limiting runs on every request, as in
// production, without one VU's sustained request rate standing in for a single abusive user.
const rand = (n) => Math.floor(Math.random() * n)
const visitor = () => ({ headers: { 'X-Real-IP': `198.51.${rand(256)}.${rand(256)}` } })

let eventIds = []

export function setup() {
  const res = http.get(`${BASE}/api/events?status=all&limit=50`)
  const ids = res.status === 200 ? res.json().map((e) => e.id) : []
  console.log(`setup: ${ids.length} events to sample (status ${res.status})`)
  return { ids }
}

export function rest(data) {
  eventIds = data.ids
  const view = VIEWS[Math.floor(Math.random() * VIEWS.length)]
  const r = Math.random()
  let res
  if (r < 0.45) res = http.get(`${BASE}/api/cells?bbox=${view}`, { ...visitor(), tags: { name: 'cells' } })
  else if (r < 0.7) res = http.get(`${BASE}/api/events?status=active&bbox=${view}`, { ...visitor(), tags: { name: 'events' } })
  else if (r < 0.85 && eventIds.length) {
    const id = eventIds[Math.floor(Math.random() * eventIds.length)]
    res = http.get(`${BASE}/api/events/${id}`, { ...visitor(), tags: { name: 'event' } })
  } else if (r < 0.95) res = http.get(`${BASE}/api/stats`, { ...visitor(), tags: { name: 'stats' } })
  else res = http.get(`${BASE}/api/timeline?hours=24`, { ...visitor(), tags: { name: 'timeline' } })
  check(res, { 'status 200': (x) => x.status === 200 })
}

export function live() {
  const view = VIEWS[__VU % VIEWS.length].split(',').map(Number)
  const opened = Date.now()
  let first = true
  ws.connect(`${WS_BASE}/ws/live`, visitor(), (socket) => {
    socket.on('open', () => socket.send(JSON.stringify({ bbox: view })))
    socket.on('message', () => {
      if (first) {
        wsFirstFrame.add(Date.now() - opened)
        first = false
      }
    })
    socket.setTimeout(() => socket.close(), 55_000 + Math.random() * 10_000)
  })
  sleep(1)
}
