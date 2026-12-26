import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, Crosshair, Focus, Maximize2, Minimize2, Layers, Minus, Plus, Route, Workflow, X } from 'lucide-react'
import { EventRow, Trace, Translate, View, eventTitle, opInfo, relation, pathBetween } from './model'

import OrbitGraph, { Tape } from './Orbit'
import { HostGroups, Playback } from './Playback'

const W = 186, H = 62
type Point = { x: number; y: number }
type Position = Point & { event: EventRow; level: number }
type Transform = Point & { scale: number }
type Size = { w: number; h: number }

// Fold a long path to fit the available canvas. Allow single-edge branches only
// where they can join their parent without crossing the path or another link.
function fold(lanes: EventRow[][], links: Trace['links'], parents: Map<string, Set<string>>,
  aspect: (w: number, h: number) => number) {
  if (lanes.length < 4 || lanes.length > 64) return
  const chain = [lanes.at(-1)![0]]
  for (let i = lanes.length - 2; i >= 0; i--) {
    const prev = lanes[i].find(e => parents.get(chain[0].id)?.has(e.id))
    if (!prev) return
    chain.unshift(prev)
  }
  const index = new Map(chain.map((e,i) => [e.id,i]))
  const leaves = lanes.flat().filter(e => !index.has(e.id))
  const joins = new Map<string, string>()
  for (const [a,b] of links) {
    const i = index.get(a), j = index.get(b)
    if (i != null && j != null) {
      if (j !== i + 1) return
    } else {
      const [leaf, base] = i == null ? [a,b] : [b,a]
      if (!index.has(base) || (joins.has(leaf) && joins.get(leaf) !== base)) return
      joins.set(leaf, base)
    }
  }
  let score = 0, best: Map<string, Position> | undefined
  for (const vertical of [true, false]) {
    span: for (let step = 2; step <= lanes.length; step++) {
      const slots = new Map<string, Position>()
      const used = new Set<string>()
      const place = (event: EventRow, x: number, y: number) => {
        const cell = x + ',' + y
        if (used.has(cell)) return false
        slots.set(event.id, { event, x, y, level: 0 })
        used.add(cell)
        return true
      }
      chain.forEach((event, i) => {
        const x = Math.floor(i / step)
        const y = x % 2 === 0 ? i % step : step - 1 - (i % step)
        place(event, x, y)
      })
      for (const event of leaves) {
        const base = slots.get(joins.get(event.id)!)
        if (!base) return
        const {x, y} = base
        if (!(place(event, x+1, y) || place(event, x-1, y) ||
              place(event, x, y+1) || place(event, x, y-1))) continue span
      }
      const xs: number[] = [], ys: number[] = []
      slots.forEach(n => {
        const { x, y } = n
        xs.push(n.x = (vertical ? x : y) * 270)
        ys.push(n.y = (vertical ? y : x) * 140)
      })
      const fit = aspect(Math.max(...xs) - Math.min(...xs) + W, Math.max(...ys) - Math.min(...ys) + H)
      if (fit > score) { score = fit; best = slots }
    }
  }
  return best
}

function layout(trace: Trace, size: Size) {
  const rows = [...trace.context, ...trace.events].sort((a, b) => a.t - b.t)
  const levels = new Map(rows.map(e => [e.id, 0]))
  const parents = new Map<string, Set<string>>()
  for (const [from, to] of trace.links) {
    if (!parents.has(to)) parents.set(to, new Set())
    parents.get(to)!.add(from)
  }
  // The engine emits time-ordered links. Give each generation enough room for the
  // longest incoming path, while leaving events at the same depth side by side.
  const lanes: EventRow[][] = []
  for (const event of rows) {
    let rank = 0
    parents.get(event.id)?.forEach(id => { rank = Math.max(rank, (levels.get(id) ?? -1) + 1) })
    levels.set(event.id, rank)
    ;(lanes[rank] ??= []).push(event)
  }
  const width = Math.max(1, ...lanes.map(l => l.length))
  const slots = Math.max(1, lanes.length)
  const vStep = 110, hStep = 268
  const aspect = (x: number, y: number) => Math.min((size.w - 60) / x, (size.h - 80) / y)
  const wide = aspect(hStep * slots, 94 * width) > aspect(224 * width, vStep * slots)
  const folded = fold(lanes, trace.links, parents, aspect)
  const positions = folded ?? new Map<string, Position>()
  if (!folded) lanes.forEach((lane, rank) => lane.forEach((event, i) => {
    const offset = i - (lane.length - 1) / 2
    const shift = lane.length === 1 && slots > 1 ? Math.sin(rank * Math.PI / 2) : 0
    const x = wide ? rank * hStep : offset * 224 + shift * 74
    const y = wide ? offset * 94 + shift * 36 : rank * vStep
    positions.set(event.id, { x, y, event, level: rank })
  }))
  const nodes = Array.from(positions.values())
  const minX = Math.min(...nodes.map(n => n.x)), minY = Math.min(...nodes.map(n => n.y))
  const maxX = Math.max(...nodes.map(n => n.x)), maxY = Math.max(...nodes.map(n => n.y))
  const w = Math.max(W, maxX - minX + W), h = Math.max(H, maxY - minY + H)
  const ratio = Math.min(1.22, aspect(w, h))
  const scale = Math.abs(ratio - 1) < .025 ? 1 : Math.max(.08, ratio)
  const fit = { scale, x: Math.round((size.w - (maxX + minX) * scale) / 2),
    y: Math.round((size.h - (maxY + minY) * scale) / 2) }
  return { nodes, positions, wide, folded, fit }
}

function route(a: Position, b: Position, wide: boolean, side: number) {
  const dx = b.x - a.x, dy = b.y - a.y
  const sx = a.x + (wide ? Math.sign(dx) * W / 2 : side)
  const sy = a.y + (wide ? side : Math.sign(dy) * H / 2)
  const tx = b.x - (wide ? Math.sign(dx) * W / 2 : -side)
  const ty = b.y - (wide ? -side : Math.sign(dy) * H / 2)
  let x = (sx + tx) / 2, y = (sy + ty) / 2
  let path = wide ? 'C' + [x, sy, x, ty, tx, ty] : 'C' + [sx, y, tx, y, tx, ty]
  if (b.level > a.level + 1) {
    // Bypass intermediate nodes on long dependencies.
    if (wide) {
      y += (dy < 0 ? -1 : 1) * (H + 45)
      path = 'C' + [sx + 64, y, tx - 64, y, tx, ty]
      y = (sy + ty + 6 * y) / 8
    } else {
      x += (dx < 0 ? -1 : 1) * (W + 45)
      path = 'C' + [x, sy + 45, x, ty - 45, tx, ty]
      x = (sx + tx + 6 * x) / 8
    }
  }
  return { path: 'M' + [sx, sy] + path, x, y }
}

type GraphProps = {
  locked:boolean
  view: View
  path: string[]; spotlight: (ids: string[]) => void
  playing: boolean; play: (on: boolean) => void; onStep: (event: EventRow) => void
  trace: Trace; seed: string; active?: string; t: Translate; full: boolean
  select: (e: EventRow) => void; restart: (e: EventRow) => void
  toggle: () => void; expand: () => void
}

export default function Graph({ locked, view, trace, seed, active, t, select, restart, full, toggle, expand, path, spotlight, playing, play, onStep }: GraphProps) {
  const [grouped, group] = useState(false)
  const [orbit, tilt] = useState(false)
  const [tape, keep] = useState<Tape>()
  const [cursor, position] = useState<number | null>(null)
  const events = useMemo(() => [...trace.context, ...trace.events].sort((a,b) => a.t-b.t), [trace])
  const pathTo = useMemo(() => pathBetween(trace, seed, active), [trace, seed, active])
  const step = useCallback((index: number | null) => {
    position(index)
    if (index != null) onStep(events[index])
  }, [events, onStep])
  const featured = path.length ? new Set(path) : cursor !== null ? new Set(events.slice(0,cursor+1).map(e=>e.id)) : null
  const pathEdges = new Set(path.slice(1).map((next,i)=>JSON.stringify([path[i],next])))
  const pick = (e: EventRow) => { position(null); group(false); select(e) }
  useEffect(() => {
    if (path.length) { position(null); group(false); play(false) }
  }, [path, play])
  useEffect(() => {
    if (cursor !== null && events[cursor]?.id !== active) position(null)
  }, [active, cursor, events])
  const canvas = useRef<HTMLDivElement>(null)
  const drag = useRef<{ from: Point; pan: Transform }>()
  const [size, resize] = useState<Size>({ w: 740, h: 680 })
  const graph = useMemo(() => layout(trace, size), [trace, size])
  const [custom, set] = useState<Transform>()
  const pan = custom || graph.fit
  const { x, y, scale } = pan
  const context = new Set(trace.context.map(e => e.id))
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      const { width: w, height: h } = entry.contentRect
      if (w && h) resize({ w, h })
    })
    if (canvas.current) observer.observe(canvas.current)
    return () => observer.disconnect()
  }, [grouped,orbit])
  useEffect(() => set(undefined), [graph])
  const move = (ratio: number, px = size.w / 2, py = size.h / 2) => {
    const next = Math.min(2.5, Math.max(.06, scale * ratio))
    set({ scale: next, x: px + (x - px) * next / scale, y: py + (y - py) * next / scale })
  }
  const parent = new Map<string, number>()
  for (const [a, b] of trace.links) {
    const key = JSON.stringify([a, b])
    parent.set(key, (parent.get(key) || 0) + 1)
  }
  return <section className="graph">
    <div className="sectionTitle">
      <Workflow size={17} />{t('事件关联图', 'Event graph')}
      <span className="small">{graph.nodes.length} {t('个节点', 'nodes')} · {trace.links.length} {t('条边', 'edges')}</span>
      <div className="flex" />
      <button className="graphOption orbitToggle" data-action="orbit" aria-pressed={orbit&&!grouped} title={t('切换二维图与三维主机图','Toggle 2D and 3D host map')}
        onClick={()=>{play(false);tilt(grouped||!orbit);group(false)}}>{orbit&&!grouped?'2D':'3D'}</button>
      {!grouped && <button className="graphOption" data-action="path" aria-pressed={!!path.length}
        disabled={!path.length && !pathTo.length}
        title={path.length ? t('解除路径聚焦','Clear path') : t('选择与起点相连的节点，聚焦有向路径','Pick a connected event to highlight a directed path')}
        onClick={() => spotlight(path.length ? [] : pathTo)}>
        {path.length ? <X/> : <Route/>}
        <span>{path.length ? t('路径','Path') + ' · ' + path.length : t('聚焦路径','Focus path')}</span>
      </button>}
      <button data-action="group-view" aria-pressed={grouped} className="graphOption" title={t('按主机和动作折叠','Group by host and action')}
        onClick={() => { play(false); spotlight([]); position(null); group(!grouped) }}>
        <Layers/><span>{grouped ? t('展开','Expand') : t('折叠','Group')}</span>
      </button>
      <button className="icon" title={full ? t('退出全屏', 'Exit focus') : t('专注模式', 'Focus mode')} onClick={toggle}>
        {full ? <Minimize2 /> : <Maximize2 />}
      </button>
    </div>
    {grouped ? <HostGroups trace={trace} t={t} view={view} seed={seed} active={active} pick={pick}/> : orbit ? <>
      <OrbitGraph {...{view,t,trace,events,active,seed,select:pick,restart,path,play,cursor,step,playing,onStep,expand,tape,keep,locked}}/>
      <Playback events={events} t={t} playing={playing} play={play} cursor={cursor} step={step}/>
    </> : <>
    <div className="canvas" ref={canvas}
      onWheel={e => {
        const r = e.currentTarget.getBoundingClientRect()
        move(Math.exp(-Math.max(-100, Math.min(100, e.deltaY)) / 400), e.clientX - r.x, e.clientY - r.y)
      }}
      onPointerDown={e => {
        if (e.button !== 0 || (e.target as Element).closest('button')) return
        drag.current = { from: { x: e.clientX, y: e.clientY }, pan }
        e.currentTarget.setPointerCapture(e.pointerId)
      }}
      onPointerMove={e => {
        const d = drag.current
        if (d && e.currentTarget.hasPointerCapture(e.pointerId)) {
          set({ ...d.pan, x: d.pan.x + e.clientX - d.from.x, y: d.pan.y + e.clientY - d.from.y })
        }
      }}
      onLostPointerCapture={() => { drag.current = undefined }}
      onDoubleClick={e => { if (!(e.target as Element).closest('button')) set(undefined) }}>
      <div className="scene" style={{ transform: 'translate(' + x + 'px,' + y + 'px) scale(' + scale + ')' }}>
        <svg className="links" width="1" height="1" aria-hidden>
          <defs>
            {['actor', 'version', 'network', 'create'].map(k => <marker key={k} id={k} markerUnits="userSpaceOnUse"
              markerWidth="10" markerHeight="10" orient="auto" refX="9" refY="5">
              <path d="M0 1 L9 5 L0 9 Z" fill={'var(--' + k + ')'} />
            </marker>)}
          </defs>
          {trace.links.map(([a, b, kind], i) => {
            const start = graph.positions.get(a), end = graph.positions.get(b)
            if (!(start && end)) return null
            const dual = parent.get(JSON.stringify([a, b]))! > 1
            const horizontal = graph.folded ? start.y === end.y : graph.wide
            const r = route(start, end, horizontal, dual ? (kind === 'actor' ? 14 : -14) : 0)
            const color = 'var(--' + kind + ', var(--muted))'
            const faded = featured && (path.length ? !pathEdges.has(JSON.stringify([a,b])) : !(featured.has(a) && featured.has(b)))
            return <g key={i} opacity={faded ? .16 : 1}>
              <path data-kind={kind} d={r.path} fill="none" stroke={color} strokeWidth={active === a || active === b ? 2.5 : 1.75}
                strokeDasharray={kind === 'actor' ? '5 5' : undefined}
                markerEnd={['actor', 'version', 'network', 'create'].includes(kind) ? 'url(#' + kind + ')' : undefined} />
              {scale > .63 && <g transform={'translate(' + r.x + ' ' + r.y + ')'}>
                <rect x="-32" y="-9" width="64" height="18" rx="5" fill="var(--canvas)" />
                <text x="0" y="4" textAnchor="middle" fontSize="11" fill={color}>{relation(kind, t)}</text>
              </g>}
            </g>
          })}
        </svg>
        {graph.nodes.map(({ event: e, x: left, y: top }) => {
          const item = view(e)
          const { Icon, label, tone } = opInfo(e.op, t)
          return <button className={['node', tone, active === e.id ? 'chosen' : '', featured && !featured.has(e.id) ? 'faded' : '', context.has(e.id) ? 'context' : ''].join(' ')}
            style={{ left: left - W / 2, top: top - H / 2, width: W, height: H }} key={e.id} data-id={item.id}
            aria-pressed={active===e.id} aria-keyshortcuts="Alt+Enter"
            aria-label={item.host+' · '+eventTitle(item)+' · '+label+(seed===e.id?t(' · 起点',' · Seed'):'')+(context.has(e.id)?t(' · 窗外',' · Outside'):'')}
            onKeyDown={ev=>{if(ev.altKey&&ev.key==='Enter'){ev.preventDefault();if(!ev.repeat)restart(e)}}}
            title={item.host + '  /  ' + eventTitle(item) + '\n' + t('双击以此事件为起点', 'Double-click to trace from this event')}
            onClick={() => pick(e)} onDoubleClick={() => restart(e)}>
            <span className="chip"><Icon /></span>
            <span className="nodeText"><strong>{label}</strong><code dir="auto">{eventTitle(item)}</code></span>
            {seed === e.id && <span className="seed" title={t('查询起点', 'Seed')}><Crosshair size={15} /></span>}
            {context.has(e.id) && <small>{t('窗外', 'Outside')}</small>}
          </button>
        })}
      </div>
      {!trace.links.length && <div className="noLinks">
        {t('在当前视图与时间范围内没有关联边', 'No links in this view and time range')}
      </div>}
      {trace.truncated && <button onClick={expand} className="warning truncated">
        <AlertTriangle size={14} />{t('结果已截断，调整限制', 'Truncated. Adjust limits')}{trace.reason && ' · ' + trace.reason}
      </button>}
    </div>
    <Playback events={events} t={t} playing={playing} play={play} cursor={cursor} step={step}/>
    <div className="graphFoot">
      <span className="key"><i/>{t('规则推导', 'Derived')}</span>
      <span className="key dashed"><i/>{t('可能依赖', 'Candidate')}</span>
      <div className="flex" />
      <button className="icon" title={t('缩小', 'Zoom out')} onClick={() => move(.8)}><Minus /></button>
      <button className="percent mono" title={t('实际大小', 'Reset zoom')} onClick={() => move(1 / scale)}>{Math.round(scale * 100)}%</button>
      <button className="icon" title={t('放大', 'Zoom in')} onClick={() => move(1.25)}><Plus /></button>
      <button className="icon" title={t('适应画布', 'Fit graph')} onClick={() => set(undefined)}><Focus /></button>
    </div>
    </>}
  </section>
}
