import { MapboxOverlay } from '@deck.gl/mapbox'
import { H3HexagonLayer } from '@deck.gl/geo-layers'
import { ScatterplotLayer } from '@deck.gl/layers'
import * as maplibregl from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import { useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import type { BBox, Cell, LiveEvent } from './api'

// MapLibre resolves its worker relative to its own module, which no longer exists once bundled.
maplibregl.setWorkerUrl(workerUrl)

const STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json'
const MIN_AIRCRAFT = 3

type RGBA = [number, number, number, number]

function cellColor(c: Cell): RGBA {
  if (c.total < MIN_AIRCRAFT) return [139, 148, 158, 40]
  if (c.pct_bad > 10) return [248, 81, 73, 190]
  if (c.pct_bad >= 2) return [210, 153, 34, 170]
  return [46, 160, 67, 90]
}

interface Props {
  cells: Cell[]
  events?: LiveEvent[]
  highlight?: string[]
  focus?: { center: [number, number]; zoom?: number; key: string } | null
  initialView?: { center: [number, number]; zoom: number }
  onBounds?: (b: BBox) => void
  onSelectEvent?: (id: string) => void
  onHover?: (c: Cell | null) => void
}

export default function HexMap({ cells, events = [], highlight, focus, initialView, onBounds, onSelectEvent, onHover }: Props) {
  const container = useRef<HTMLDivElement>(null)
  const map = useRef<maplibregl.Map | null>(null)
  const overlay = useRef<MapboxOverlay | null>(null)
  const handlers = useRef({ onBounds, onSelectEvent, onHover })
  useLayoutEffect(() => {
    handlers.current = { onBounds, onSelectEvent, onHover }
  })

  useEffect(() => {
    if (!container.current) return
    const m = new maplibregl.Map({
      container: container.current,
      style: STYLE,
      center: initialView?.center ?? [24, 50],
      zoom: initialView?.zoom ?? 3.2,
      attributionControl: { compact: true, customAttribution: 'Aircraft data: adsb.fi, adsb.lol contributors (ODbL)' },
    })
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right')
    const o = new MapboxOverlay({ interleaved: false, layers: [] })
    m.addControl(o)
    const emit = () => {
      const b = m.getBounds()
      handlers.current.onBounds?.([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()])
    }
    m.on('load', emit)
    m.once('load', () => {
      // Compact attribution starts expanded; collapse it to the (i) button so it doesn't cover the legend.
      container.current?.querySelector('.maplibregl-compact-show')?.classList.remove('maplibregl-compact-show')
    })
    m.on('moveend', emit)
    map.current = m
    overlay.current = o
    return () => {
      m.remove()
      map.current = null
    }
    // The map is created once; view changes go through `focus`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (focus && map.current) map.current.flyTo({ center: focus.center, zoom: focus.zoom ?? 5.5, speed: 1.6 })
  }, [focus])

  const eventCells = useMemo(() => {
    const ids = new Map<string, LiveEvent>()
    for (const e of events) for (const c of e.cells) ids.set(c, e)
    return ids
  }, [events])

  useEffect(() => {
    const layers = [
      new H3HexagonLayer<Cell>({
        id: 'cells',
        data: cells,
        getHexagon: (c) => c.cell,
        getFillColor: cellColor,
        getLineColor: (c) => (c.spoofed > 0 ? [188, 140, 255, 255] : [0, 0, 0, 0]),
        getLineWidth: (c) => (c.spoofed > 0 ? 3 : 0),
        lineWidthUnits: 'pixels',
        extruded: false,
        stroked: true,
        pickable: true,
        onHover: (info) => handlers.current.onHover?.((info.object as Cell) ?? null),
        onClick: (info) => {
          const e = info.object ? eventCells.get((info.object as Cell).cell) : undefined
          if (e) handlers.current.onSelectEvent?.(e.id)
        },
        updateTriggers: { getFillColor: [cells], getLineColor: [cells] },
      }),
      new H3HexagonLayer<string>({
        id: 'event-outline',
        data: highlight ?? [...eventCells.keys()],
        getHexagon: (c) => c,
        filled: false,
        stroked: true,
        getLineColor: [255, 255, 255, 200],
        getLineWidth: 1.5,
        lineWidthUnits: 'pixels',
      }),
      new ScatterplotLayer<LiveEvent>({
        id: 'event-markers',
        data: events.filter((e) => e.centroid),
        getPosition: (e) => e.centroid!,
        getRadius: 7,
        radiusUnits: 'pixels',
        getFillColor: (e) => (e.kind === 'spoofing' ? [188, 140, 255, 255] : [248, 81, 73, 255]),
        getLineColor: [255, 255, 255, 255],
        lineWidthMinPixels: 2,
        stroked: true,
        pickable: true,
        onClick: (info) => info.object && handlers.current.onSelectEvent?.((info.object as LiveEvent).id),
      }),
    ]
    overlay.current?.setProps({ layers })
  }, [cells, events, eventCells, highlight])

  return <div ref={container} className="map" />
}
