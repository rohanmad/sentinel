import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api, apiKey, ApiError } from '../api'

interface Area { id: number; name: string }
interface Rule { id: number; area_id: number; channel: string; min_severity: string; kinds: string[]; enabled: boolean }
interface Notification { id: number; event_id: string; change: string; status: string; attempts: number; created_at: string; sent_at: string | null }

function Account({ onReady }: { onReady: () => void }) {
  const [email, setEmail] = useState('')
  const [key, setKey] = useState('')
  const [created, setCreated] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const signUp = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    try {
      const res = await api<{ api_key: string }>('/accounts', { method: 'POST', body: JSON.stringify({ email }) })
      apiKey.set(res.api_key)
      setCreated(res.api_key)
    } catch (err) {
      setError((err as Error).message)
    }
  }

  const useKey = (e: FormEvent) => {
    e.preventDefault()
    apiKey.set(key.trim())
    onReady()
  }

  if (created)
    return (
      <div className="card">
        <h2>Your API key</h2>
        <p>Save it now. It is stored in this browser, but we can't show it again.</p>
        <code className="key">{created}</code>
        <button onClick={onReady}>Continue</button>
      </div>
    )

  return (
    <div className="two-col">
      <form className="card" onSubmit={signUp}>
        <h2>Create an account</h2>
        <p className="muted small">An account gets you an API key for alerts and the REST API.</p>
        <input type="email" required placeholder="you@example.com" value={email} onChange={(e) => setEmail(e.target.value)} />
        <button type="submit">Get API key</button>
        {error && <p className="error">{error}</p>}
      </form>
      <form className="card" onSubmit={useKey}>
        <h2>I have a key</h2>
        <input required placeholder="snt_…" value={key} onChange={(e) => setKey(e.target.value)} />
        <button type="submit">Use key</button>
      </form>
    </div>
  )
}

export default function AlertsPage() {
  const [ready, setReady] = useState(Boolean(apiKey.get()))
  const [me, setMe] = useState<{ email: string } | null>(null)
  const [areas, setAreas] = useState<Area[]>([])
  const [rules, setRules] = useState<Rule[]>([])
  const [notes, setNotes] = useState<Notification[]>([])
  const [msg, setMsg] = useState<string | null>(null)
  const [area, setArea] = useState({ name: '', lat: '55.0', lon: '20.0', radius: '150' })
  const [rule, setRule] = useState({ area_id: '', channel: 'discord', target: '', min_severity: 'medium' })

  const load = useCallback(async () => {
    try {
      setMe(await api('/me'))
      const [a, r, n] = await Promise.all([api<Area[]>('/areas'), api<Rule[]>('/alert-rules'), api<Notification[]>('/notifications')])
      setAreas(a)
      setRules(r)
      setNotes(n)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        apiKey.clear()
        setReady(false)
      }
    }
  }, [])

  useEffect(() => {
    // load() only sets state after awaiting the API, which is the external system this effect syncs with.
    // oxlint-disable-next-line react/set-state-in-effect
    if (ready) load()
  }, [ready, load])

  if (!ready) return <div className="page"><h1>Alerts</h1><Account onReady={() => setReady(true)} /></div>

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setMsg(null)
    try {
      await fn()
      setMsg(ok)
      await load()
    } catch (err) {
      setMsg(`Error: ${(err as Error).message}`)
    }
  }

  const addArea = (e: FormEvent) => {
    e.preventDefault()
    run(
      () => api('/areas', { method: 'POST', body: JSON.stringify({ name: area.name, center: [Number(area.lon), Number(area.lat)], radius_nm: Number(area.radius) }) }),
      'Area saved.',
    )
  }

  const addRule = (e: FormEvent) => {
    e.preventDefault()
    run(
      () => api('/alert-rules', { method: 'POST', body: JSON.stringify({ ...rule, area_id: Number(rule.area_id) }) }),
      'Alert rule created.',
    )
  }

  return (
    <div className="page">
      <h1>Alerts</h1>
      <p className="muted">
        Signed in as {me?.email}.{' '}
        <button className="link" onClick={() => { apiKey.clear(); setReady(false) }}>Sign out</button>
      </p>
      {msg && <p className={msg.startsWith('Error') ? 'error' : 'ok'}>{msg}</p>}

      <div className="two-col">
        <form className="card" onSubmit={addArea}>
          <h2>1. Watch an area</h2>
          <label>Name<input required value={area.name} onChange={(e) => setArea({ ...area, name: e.target.value })} placeholder="Baltic approach" /></label>
          <div className="row">
            <label>Latitude<input required value={area.lat} onChange={(e) => setArea({ ...area, lat: e.target.value })} /></label>
            <label>Longitude<input required value={area.lon} onChange={(e) => setArea({ ...area, lon: e.target.value })} /></label>
            <label>Radius (nm)<input required value={area.radius} onChange={(e) => setArea({ ...area, radius: e.target.value })} /></label>
          </div>
          <button type="submit">Save area</button>
          <ul className="list">{areas.map((a) => (
            <li key={a.id}>{a.name} <button type="button" className="link" onClick={() => run(() => api(`/areas/${a.id}`, { method: 'DELETE' }), 'Area deleted.')}>delete</button></li>
          ))}</ul>
        </form>

        <form className="card" onSubmit={addRule}>
          <h2>2. Send alerts</h2>
          <label>Area
            <select required value={rule.area_id} onChange={(e) => setRule({ ...rule, area_id: e.target.value })}>
              <option value="">Choose…</option>
              {areas.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
          </label>
          <div className="row">
            <label>Channel
              <select value={rule.channel} onChange={(e) => setRule({ ...rule, channel: e.target.value })}>
                <option value="discord">Discord webhook</option>
                <option value="webhook">Generic webhook</option>
              </select>
            </label>
            <label>Minimum severity
              <select value={rule.min_severity} onChange={(e) => setRule({ ...rule, min_severity: e.target.value })}>
                <option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
              </select>
            </label>
          </div>
          <label>Webhook URL<input required type="url" value={rule.target} onChange={(e) => setRule({ ...rule, target: e.target.value })} placeholder="https://discord.com/api/webhooks/…" /></label>
          <button type="submit">Create rule</button>
          <ul className="list">{rules.map((r) => (
            <li key={r.id}>
              {areas.find((a) => a.id === r.area_id)?.name ?? `area ${r.area_id}`} → {r.channel} ({r.min_severity}+){' '}
              <button type="button" className="link" onClick={() => run(() => api(`/alert-rules/${r.id}/test`, { method: 'POST' }), 'Test alert delivered.')}>test</button>{' '}
              <button type="button" className="link" onClick={() => run(() => api(`/alert-rules/${r.id}`, { method: 'DELETE' }), 'Rule deleted.')}>delete</button>
            </li>
          ))}</ul>
        </form>
      </div>

      <div className="card">
        <h2>Delivery log</h2>
        {notes.length === 0 ? <p className="muted small">No alerts sent yet.</p> : (
          <table>
            <thead><tr><th>Event</th><th>Change</th><th>Status</th><th>Attempts</th><th>Sent</th></tr></thead>
            <tbody>{notes.map((n) => (
              <tr key={n.id}><td><a href={`/events/${n.event_id}`}>{n.event_id}</a></td><td>{n.change}</td><td>{n.status}</td><td>{n.attempts}</td><td>{n.sent_at ? new Date(n.sent_at).toLocaleString() : '—'}</td></tr>
            ))}</tbody>
          </table>
        )}
      </div>
    </div>
  )
}
