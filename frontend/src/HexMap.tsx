import { MapboxOverlay } from '@deck.gl/mapbox'
import { H3HexagonLayer } from '@deck.gl/geo-layers'
import { LineLayer, ScatterplotLayer } from '@deck.gl/layers'
import * as maplibregl from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import { useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import type { BBox, Cell, LiveEvent, Region } from './api'

// MapLibre resolves its worker relative to its own module, which no longer exists once bundled.
maplibregl.setWorkerUrl(workerUrl)

const STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json'
const MIN_AIRCRAFT = 3
const METERS_PER_NM = 1852

type RGBA = [number, number, number, number]

/** A line drawn over the map, e.g. an aircraft's flight path segment or a position jump. */
export interface MapLine {
  id: string
  from: [number, number]
  to: [number, number]
  color: RGBA
  width?: number
}

/** A marker drawn over the map, e.g. a flight's current position or where its GPS degraded. */
export interface MapPoint {
  id: string
  position: [number, number]
  color: RGBA
  radius?: number
}

export type HoverInfo =
  | { kind: 'cell'; cell: Cell; event?: LiveEvent; x: number; y: number }
  | { kind: 'event'; event: LiveEvent; x: number; y: number }

function cellColor(c: Cell): RGBA {
  if (c.total < MIN_AIRCRAFT) return [139, 148, 158, 45]
  if (c.pct_bad > 10) return [248, 81, 73, 195]
  if (c.pct_bad >= 2) return [210, 153, 34, 175]
  return [46, 160, 67, 95]
}

interface Props {
  cells: Cell[]
  events?: LiveEvent[]
  regions?: Region[]
  showRegions?: boolean
  lines?: MapLine[]
  points?: MapPoint[]
  highlight?: string[]
  selectedEventId?: string | null
  selectedCellId?: string | null
  focus?: { center: [number, number]; zoom?: number; key: string } | null
  initialView?: { center: [number, number]; zoom: number }
  onBounds?: (b: BBox) => void
  onSelectEvent?: (event: LiveEvent) => void
  onSelectCell?: (cell: Cell) => void
  onClearSelection?: () => void
  onHover?: (info: HoverInfo | null) => void
}

export default function HexMap({
  cells,
  events = [],
  regions = [],
  showRegions = false,
  lines = [],
  points = [],
  highlight,
  selectedEventId,
  selectedCellId,
  focus,
  initialView,
  onBounds,
  onSelectEvent,
  onSelectCell,
  onClearSelection,
  onHover,
}: Props) {
  const container = useRef<HTMLDivElement>(null)
  const map = useRef<maplibregl.Map | null>(null)
  const overlay = useRef<MapboxOverlay | null>(null)

  const eventCells = useMemo(() => {
    const ids = new Map<string, LiveEvent>()
    for (const e of events) for (const c of e.cells) ids.set(c, e)
    return ids
  }, [events])

  const handlers = useRef({ onBounds, onSelectEvent, onSelectCell, onClearSelection, onHover, eventCells })
  useLayoutEffect(() => {
    handlers.current = { onBounds, onSelectEvent, onSelectCell, onClearSelection, onHover, eventCells }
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
    const o = new MapboxOverlay({
      interleaved: false,
      layers: [],
      onHover: (info) => {
        const canvas = m.getCanvas()
        if (!info.object || !info.layer) {
          canvas.style.cursor = ''
          handlers.current.onHover?.(null)
          return
        }
        canvas.style.cursor = 'pointer'
        if (info.layer.id === 'event-markers') {
          handlers.current.onHover?.({ kind: 'event', event: info.object as LiveEvent, x: info.x, y: info.y })
        } else if (info.layer.id === 'cells') {
          const cell = info.object as Cell
          const event = handlers.current.eventCells.get(cell.cell)
          handlers.current.onHover?.({ kind: 'cell', cell, event, x: info.x, y: info.y })
        }
      },
      onClick: (info) => {
        if (!info.object || !info.layer) {
          handlers.current.onClearSelection?.()
          return
        }
        if (info.layer.id === 'event-markers') {
          handlers.current.onSelectEvent?.(info.object as LiveEvent)
        } else if (info.layer.id === 'cells') {
          const cell = info.object as Cell
          const event = handlers.current.eventCells.get(cell.cell)
          if (event) handlers.current.onSelectEvent?.(event)
          else handlers.current.onSelectCell?.(cell)
        }
      },
    })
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

  const selectedCells = useMemo(() => {
    if (selectedEventId) {
      const ev = events.find((e) => e.id === selectedEventId)
      return ev ? ev.cells : []
    }
    return selectedCellId ? [selectedCellId] : []
  }, [events, selectedEventId, selectedCellId])

  useEffect(() => {
    const layers = [
      ...(showRegions && regions.length > 0
        ? [
            new ScatterplotLayer<Region>({
              id: 'monitored-regions',
              data: regions,
              getPosition: (r) => [r.lon, r.lat],
              getRadius: (r) => r.radius_nm * METERS_PER_NM,
              radiusUnits: 'meters',
              filled: true,
              stroked: true,
              getFillColor: [88, 166, 255, 10],
              getLineColor: [88, 166, 255, 65],
              lineWidthMinPixels: 1,
              pickable: false,
            }),
          ]
        : []),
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
        updateTriggers: { getFillColor: [cells], getLineColor: [cells] },
      }),
      new LineLayer<MapLine>({
        id: 'overlay-lines',
        data: lines,
        getSourcePosition: (l) => l.from,
        getTargetPosition: (l) => l.to,
        getColor: (l) => l.color,
        getWidth: (l) => l.width ?? 3,
        widthUnits: 'pixels',
        pickable: false,
      }),
      new ScatterplotLayer<MapPoint>({
        id: 'overlay-points',
        data: points,
        getPosition: (p) => p.position,
        getFillColor: (p) => p.color,
        getLineColor: [255, 255, 255, 255],
        getRadius: (p) => p.radius ?? 5,
        radiusUnits: 'pixels',
        stroked: true,
        lineWidthMinPixels: 1.5,
        pickable: false,
      }),
      new H3HexagonLayer<string>({
        id: 'event-outline',
        data: highlight ?? [...eventCells.keys()],
        getHexagon: (c) => c,
        filled: false,
        stroked: true,
        getLineColor: [255, 255, 255, 190],
        getLineWidth: 1.5,
        lineWidthUnits: 'pixels',
      }),
      ...(selectedCells.length > 0
        ? [
            new H3HexagonLayer<string>({
              id: 'selected-outline',
              data: selectedCells,
              getHexagon: (c) => c,
              filled: false,
              stroked: true,
              getLineColor: [88, 166, 255, 255],
              getLineWidth: 3,
              lineWidthUnits: 'pixels',
            }),
          ]
        : []),
      new ScatterplotLayer<LiveEvent>({
        id: 'event-markers',
        data: events.filter((e) => e.centroid),
        getPosition: (e) => e.centroid!,
        getRadius: (e) => (e.id === selectedEventId ? 10 : 7),
        radiusUnits: 'pixels',
        getFillColor: (e) => (e.kind === 'spoofing' ? [188, 140, 255, 255] : [248, 81, 73, 255]),
        getLineColor: (e) => (e.id === selectedEventId ? [88, 166, 255, 255] : [255, 255, 255, 255]),
        lineWidthMinPixels: 2.5,
        stroked: true,
        pickable: true,
        updateTriggers: { getRadius: [selectedEventId], getLineColor: [selectedEventId] },
      }),
    ]
    overlay.current?.setProps({ layers })
  }, [cells, events, eventCells, highlight, regions, showRegions, selectedCells, selectedEventId, lines, points])

  return <div ref={container} className="map" />
}
