import { useCallback, useEffect, useRef, useState } from 'react'
import type { BBox, LiveFrame } from './api'

type Status = 'connecting' | 'live' | 'reconnecting'

/** Live cells and events over WebSocket, filtered server-side to the current map view. */
export function useLive() {
  const [frame, setFrame] = useState<LiveFrame | null>(null)
  const [status, setStatus] = useState<Status>('connecting')
  const ws = useRef<WebSocket | null>(null)
  const bbox = useRef<BBox | null>(null)

  useEffect(() => {
    let closed = false
    let attempt = 0
    let timer: ReturnType<typeof setTimeout>

    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      const q = bbox.current ? `?bbox=${bbox.current.map((v) => v.toFixed(3)).join(',')}` : ''
      const sock = new WebSocket(`${proto}://${location.host}/ws/live${q}`)
      ws.current = sock
      sock.onopen = () => {
        attempt = 0
        setStatus('live')
      }
      sock.onmessage = (e) => setFrame(JSON.parse(e.data))
      sock.onclose = () => {
        if (closed) return
        setStatus('reconnecting')
        attempt += 1
        timer = setTimeout(connect, Math.min(30_000, 1000 * 2 ** attempt))
      }
    }
    connect()
    return () => {
      closed = true
      clearTimeout(timer)
      ws.current?.close()
    }
  }, [])

  const setBBox = useCallback((b: BBox) => {
    bbox.current = b
    if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify({ bbox: b }))
  }, [])

  return { frame, status, setBBox }
}
