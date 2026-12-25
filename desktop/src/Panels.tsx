import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle, ArrowDownRight, ArrowLeft, ArrowRight, ArrowUpRight, CheckCircle2,
  ChevronLeft, ChevronRight, CircleDashed, Crosshair, FileSearch, ScanLine, Search, X,
} from 'lucide-react'
import { call } from './bridge'
import {
  CaseRef, EventRow, Evidence, Trace, Translate, View, abbreviated, eventTitle, opInfo, relation, time, utc,
} from './model'

type PaneProps = {
  view: View
  refCase: CaseRef
  t: Translate
  active?: EventRow
  trace?: Trace
  seed?: string
  select: (event: EventRow) => void
  restart: (event: EventRow, direction?: 'forward' | 'backward') => void
}
const pageSize = 80

export function Timeline({ view, refCase, seed, t, active, trace, select, restart }: PaneProps) {
  const [text, filter] = useState('')
  const [offset, page] = useState(0)
  const [list, show] = useState<{ events: EventRow[]; total: number }>()
  const [error, fail] = useState(false)
  const search = useRef<HTMLInputElement>(null)
  const highlighted = useRef<HTMLButtonElement>(null)
  const connected = new Set(trace?.events.map(e => e.id))
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '/' && !document.querySelector('dialog[open]') && !(e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLSelectElement)) {
        e.preventDefault()
        search.current?.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  useEffect(() => {
    let stale = false
    show(undefined)
    fail(false)
    const timer = setTimeout(() => {
      call('search', { ...refCase, limit: pageSize, offset, text: text.trim() })
        .then(data => { if (!stale) show(data) })
        .catch(() => { if (!stale) fail(true) })
    }, text ? 180 : 0)
    return () => { clearTimeout(timer); stale = true }
  }, [refCase, text, offset])
  useEffect(() => {
    highlighted.current?.scrollIntoView({ block: 'nearest' })
  }, [active, list])

  return <aside className="timeline">
    <div className="sectionTitle"><ScanLine size={17} />{t('事件时间线', 'Timeline')}
      {list && <span className="count">{list.total.toLocaleString()}</span>}<div className="flex"/>
      <span className="small mono">UTC</span>
    </div>
    <label className="search"><Search size={16} />
      <input ref={search} type="text" maxLength={120} aria-label={t('搜索事件','Find events')} placeholder={t('搜索 ID、主机、对象', 'Search ID, host, object')}
        value={text} onChange={e => { filter(e.target.value); page(0) }} />
      {text ? <button onClick={() => { filter(''); page(0) }} title={t('清除搜索', 'Clear search')}><X size={14}/></button> : <kbd>/</kbd>}
    </label>
    <div className="rows">
      {!list?.events.length && <div className="empty">{error ? t('无法载入事件', 'Unable to load events') :
        list ? t('没有匹配的记录', 'No matching events') : t('读取中…', 'Loading…')}</div>}
      {list?.events.map((e, i) => {
        const { Icon, label, tone } = opInfo(e.op, t)
        const item = view(e)
        const day = utc(e.t).slice(0, 10)
        const on = active?.id === e.id
        return <div key={e.id}>
          {(!i || day !== utc(list.events[i - 1].t).slice(0, 10)) && <div className="day mono">{day}</div>}
          <button className={'event ' + tone + (on ? ' active' : '')} aria-pressed={on} data-event={item.id}
            ref={on ? highlighted : undefined}
            title={item.host + ' / ' + item.id + '\n' + t('双击以此事件为起点', 'Double-click to change seed')}
            onClick={() => select(e)} onDoubleClick={() => restart(e)}>
            <span className="chip"><Icon /></span>
            <span className="eventBody">
              <span className="rowHeading">{label}<span className="flex" /><time className="mono">{time(e.t)}</time></span>
              <code dir="auto">{eventTitle(item)}</code>
            </span>
            {e.id === seed ? <Crosshair className="selectedSeed" size={13} /> :
              connected.has(e.id) && <i className="connected" />}
          </button>
        </div>
      })}
    </div>
    {list && list.total > pageSize && <div className="paging">
      <button className="icon" disabled={!offset} title={t('上一页','Previous')} onClick={() => page(offset - pageSize)}><ChevronLeft /></button>
      <span className="small mono">{offset + 1}–{offset + list.events.length} / {list.total}</span>
      <button className="icon" disabled={offset + pageSize >= list.total} title={t('下一页', 'Next')} onClick={() => page(offset + pageSize)}><ChevronRight /></button>
    </div>}
  </aside>
}

function Field({ label, value }: {label: string; value: string | number | null}) {
  return <div className="field"><dt>{label}</dt><dd dir="auto">{value ?? '—'}</dd></div>
}

export function Inspector({ view, masked, playing, t, refCase, active, trace, seed, select, restart }: PaneProps & { masked: boolean; playing: boolean }) {
  const [evidence, show] = useState<Evidence | null>()
  const [raw, reveal] = useState(false)
  const body = useRef<HTMLDivElement>(null)
  useEffect(() => {
    let stale = false
    show(undefined)
    reveal(false)
    if (body.current) body.current.scrollTop = 0
    if (active && !playing) call('evidence', { ...refCase, event_id: active.id })
      .then(data => { if (!stale) show(data) })
      .catch(() => { if (!stale) show(null) })
    return () => { stale = true }
  }, [refCase, active, playing])
  const { Icon, label, tone } = opInfo(active?.op ?? '', t)
  const item = active && view(active)
  const visible = new Map([...(trace?.context || []), ...(trace?.events || [])].map(e => [e.id, e]))
  const adjacent = trace?.links.filter(([a, b]) => a === active?.id || b === active?.id) || []
  const uncertain = adjacent.some(([,, kind]) => kind === 'actor')
  const shortSource = evidence && abbreviated(evidence.source_id, 24)
  return <aside className="inspector">
    <div className="sectionTitle"><FileSearch size={17}/>{t('证据详情', 'Evidence')}
      <div className="flex"/>
      {active && (playing ? <span className="badge">{t('回放中','Playing')}</span> : evidence === undefined ? <CircleDashed className="spin" size={14} /> :
        evidence?.verified ? <span className="verified"><CheckCircle2 size={13}/>{t('原文已核验', 'Verified')}</span> :
          <span className="warning"><AlertTriangle size={13}/>{t('未核验', 'Unverified')}</span>)}
    </div>
    {!active || !item ? <div className="empty">{t('选择一条事件查看证据','Select an event to inspect')}</div> :
      <div className="details" ref={body}>
        <div className={'detailHeader ' + tone}>
          <span className="chip"><Icon/></span>
          <div>
            <strong>{label}</strong>
            <code title={item.origin_id}>{item.origin_id}</code>
          </div>
          {active.id === seed && <span className="badge"><Crosshair size={12} />{t('起点', 'Seed')}</span>}
        </div>
        <div className="dual">
          <button data-action="from-source" onClick={() => restart(active, 'backward')}><ArrowLeft/>{t('追溯来源', 'Trace back')}</button>
          <button data-action="from-impact" onClick={() => restart(active, 'forward')}>{t('查看影响', 'Trace forward')}<ArrowRight/></button>
        </div>
        <div className="box">
          <h3>{t('事件属性', 'Event properties')}</h3>
          <dl>
            <Field label={t('时间 UTC', 'Time UTC')} value={utc(active.t)} />
            {active.lo !== active.hi && <Field label={t('误差范围', 'Uncertainty')} value={'± ' + Math.max(active.t - active.lo, active.hi - active.t) + ' μs'}/>}
            <Field label={t('主机', 'Host')} value={item.host} />
            <Field label={t('执行实体', 'Actor')} value={item.actor} />
            <Field label="PID" value={item.pid} />
            <Field label={t('目标对象', 'Object')} value={item.object} />
            <Field label={t('数据源', 'Source')} value={active.kind} />
          </dl>
        </div>
        <div className="box">
          <h3>{t('关联证据', 'Related evidence')}<span className="count">{adjacent.length}</span></h3>
          {!adjacent.length && <p className="muted">{visible.has(active.id)
            ? t('本次查询没有与此事件直接相连的边。', 'This event has no links in the current result.')
            : t('不在当前图中。可从此处发起新查询。', 'Outside this graph. Trace from here to investigate.')}</p>}
          {adjacent.map(([a, b, k], i) => {
            const earlier = a !== active.id
            const other = visible.get(earlier ? a : b)
            if (!other) return null
            const Dir = earlier ? ArrowDownRight : ArrowUpRight
            return <button key={i} className={'related ' + (k === 'actor' ? 'uncertain' : '')}
              onClick={() => select(other)} title={(earlier ? t('来自 ', 'From ') : t('指向 ', 'To ')) + view(other).origin_id}>
              <Dir size={15}/><span>{relation(k, t)}</span>
              <code>{view(other).origin_id}</code><ChevronRight size={14}/>
            </button>
          })}
          {uncertain && <p className="warning">{t('同一进程内的先后动作仅表示可能依赖，无法证明内容相同。', 'Actions in one process may be related. They do not prove shared content.')}</p>}
          {!!evidence?.issues.length && <p className="warning mono">{evidence.issues.join(' · ')}</p>}
        </div>
        {evidence && <div className="box">
          <h3>{t('原始记录', 'Source record')}</h3>
          <dl>
            <Field label={t('来源摘要', 'Source ID')} value={shortSource ?? null} />
            <Field label={evidence.coordinate === 'packet' ? t('数据包序号','Packet') :
              evidence.coordinate === 'record' ? t('记录序号','Record') : t('行号','Line')} value={evidence.line_no} />
            {!!evidence.offset_us && <Field label={t('时钟校正','Clock offset')} value={evidence.offset_us + ' μs'} />}
            {evidence.offset != null && <Field label={t('字节偏移','Byte offset')} value={evidence.offset} />}
          </dl>
          {!!evidence.rules.length && <details>
            <summary>{t('规则依据','Rules')}</summary>
            <pre>{evidence.rules.join('\n')}</pre>
          </details>}
          <button className="outline rawToggle" disabled={!evidence.verified || masked} data-action="toggle-raw"
            aria-expanded={raw} onClick={() => reveal(!raw)}>
            {masked ? t('显示原值后可查看原文', 'Reveal locally to view record') : raw ? t('隐藏原文','Hide local record') : t('查看本地原文', 'View local record')}
          </button>
          {!masked && raw && evidence.verified && <pre className="raw">{evidence.raw}</pre>}
        </div>}
      </div>}
  </aside>
}
