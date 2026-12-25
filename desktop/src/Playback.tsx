import { useEffect, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, Monitor, Pause, Play, SkipBack, SkipForward, TimerReset } from 'lucide-react'
import { EventRow, Trace, Translate, View, eventTitle, opInfo, time, utc } from './model'

type Player = {
  events: EventRow[]; t: Translate; playing: boolean
  cursor: number | null; step: (index: number | null) => void; play: (on: boolean) => void
}

export function Playback({ events, t, cursor, step, playing, play }: Player) {
  const [speed, setSpeed] = useState(1)
  const last = events.length - 1
  const pos = cursor ?? last
  const ratio = last ? pos / last : 1
  useEffect(() => {
    if (!playing) return
    if (pos === last) { play(false); return }
    const timer = setTimeout(() => step(pos + 1), 950 / speed)
    return () => clearTimeout(timer)
  }, [speed, pos, playing, last, step, play])
  if (!last) return null
  return <div className="player">
    <button className="play" data-action="play" aria-pressed={playing} title={playing ? t('暂停','Pause') : t('按时间回放查询事件','Play query events in order')}
      onClick={() => {
        if (!playing && (cursor === null || pos === last)) step(0)
        play(!playing)
      }}>{playing ? <Pause fill="currentColor"/> : <Play fill="currentColor"/>}</button>
    <button className="icon" data-action="prev" title={t('上一条','Previous event')} disabled={!pos} onClick={() => { play(false); step(pos-1) }}><SkipBack/></button>
    <button className="icon" data-action="next" title={t('下一条','Next event')} disabled={pos === last} onClick={() => { play(false); step(pos+1) }}><SkipForward/></button>
    <div className="playBar" title={t('按事件序号播放。相同时间内的顺序仅用于显示。','One step per event. Ties are ordered for display only.')}>
      <div><span style={{ width: ratio * 100 + '%' }}/>{events.map((e,i) =>
        <i key={e.id} className={i <= pos ? 'lit' : ''} style={{ left: (i / last * 100) + '%' }}/>)}</div>
      <input type="range" data-action="scrub" aria-label={t('回放位置','Replay position')} min={0} max={last} value={pos}
        onChange={e => { play(false); step(e.target.valueAsNumber) }}/>
    </div>
    <time className="mono" title={utc(events[pos].t) + ' UTC'}>{time(events[pos].t)}</time>
    <span className="count mono">{pos+1} / {events.length}</span>
    <button className="speed" data-action="speed" title={t('切换回放速度','Change playback speed')}
      onClick={() => setSpeed(speed === .5 ? 1 : speed === 1 ? 2 : speed === 2 ? 4 : .5)}>{speed}×</button>
    <button className="icon" data-action="reset-player" disabled={cursor == null} title={t('恢复快照视图','Show full result')}
      onClick={() => {play(false);step(null)}}><TimerReset/></button>
  </div>
}

type HostGroups = {
  trace: Trace; t: Translate; view: View; seed: string; active?: string; pick: (e: EventRow) => void
}

export function HostGroups({ trace, t, view, seed, active, pick }: HostGroups) {
  const groups = useMemo(() => {
    const byHost = new Map<string, Map<string, EventRow[]>>()
    for (const e of [...trace.context, ...trace.events].sort((a,b) => a.t-b.t)) {
      if (!byHost.has(e.host)) byHost.set(e.host, new Map())
      const host = byHost.get(e.host)!
      if (!host.has(e.op)) host.set(e.op, [])
      host.get(e.op)!.push(e)
    }
    return Array.from(byHost.values(), host => Array.from(host.values()))
  }, [trace])
  const [opened, show] = useState(new Set<string>())
  return <div className="hostGroups">
    <p className="muted">{groups.length} {t('台主机 · 按动作折叠。选择事件返回原始图。','hosts · Grouped by action. Pick any event to return to the graph.')}</p>
    <div className="groupGrid">
      {groups.map((host, i) => <article key={i}>
        <div className="hostLabel"><Monitor size={15}/><code>{view(host[0][0]).host}</code><span className="count">{host.flat().length}</span></div>
        {host.map(list => {
          const { Icon, label, tone } = opInfo(list[0].op,t)
          const key = list[0].id
          const open = opened.has(key)
          const Toggle = open ? ChevronDown : ChevronRight
          return <div key={key}>
            <button data-action="group" aria-expanded={open} className={'groupTitle ' + tone} onClick={() => {
              const next = new Set(opened)
              if (open) next.delete(key); else next.add(key)
              show(next)
            }}>
              <Toggle/><Icon/>{label}<div className="flex"/>
              {list.some(e => e.id === seed) && <span className="badge">{t('起点','Seed')}</span>}
              <span className="count">{list.length}</span>
            </button>
            {open && list.map(e => <button className="groupEvent" data-action="pick-group" aria-pressed={active === e.id} key={e.id}
              title={view(e).origin_id} onClick={() => pick(e)}>
              <code>{eventTitle(view(e))}</code><small className="mono">{time(e.t)}</small>
            </button>)}
          </div>
        })}
      </article>)}
    </div>
  </div>
}
