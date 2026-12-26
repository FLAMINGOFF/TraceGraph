import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  AlertCircle, ArrowLeft, ArrowRight, CheckCircle2, ChevronDown, CircleHelp, Crosshair,
  Database, Download, Eye, EyeOff, FileUp, FolderOpen, Globe2, HardDrive, Loader2, Moon,
  Lock, FlaskConical, Play, RotateCcw, ShieldCheck, SlidersHorizontal, Sun, X,
} from 'lucide-react'
import { call } from './bridge'
import { CaseItem, CaseRef, Clock, ImportOptions, EventRow, ExportOptions, Run, Params, Trace, Translate, abbreviated, defaults, original, privateView } from './model'
import { Timeline } from './Panels'
import Investigation from './Investigation'
import { CaseActions } from './Manager'
import Graph from './Graph'
import CommandCenter,{Monitor} from './CommandCenter'
const Studio = lazy(()=>import('./Studio'))
import {Login} from './Access'
import Dialogs, { DialogName, Modal } from './Dialogs'
import './styles.css'
import './workspace.css'
import './v2.css'
import './v3.css'
import './v4.css'
import './v5.css'
import './v6.css'
import AccessibilityMenu from './Accessibility'

const demoName = 'Demo-01'
const getPref = (key: string) => {
  try { return localStorage.getItem('tg-' + key) } catch { return null }
}
const writePref = (key: string, value: string) => {
  try { localStorage.setItem('tg-' + key, value) } catch { /* A session can run without preferences. */ }
}

function Brand() {
  return <div className="brand">
    <svg width="31" height="32" viewBox="0 0 32 32" fill="none" aria-hidden>
      <path d="M5 10L16 4L27 10V22L16 28L5 22Z M5 10L16 16L27 10 M16 16V28" stroke="currentColor" strokeWidth="2" />
      <g fill="currentColor">{[[5,10],[27,10],[16,28]].map(([x,y]) => <circle key={x} cx={x} cy={y} r="3.4"/>)}</g>
      <circle cx="16" cy="16" r="3.5" fill="var(--text)" />
    </svg>TraceGraph
  </div>
}

type Result = { trace: Trace; query: Params; seed: EventRow }
type Busy = 'open' | 'import' | 'export' | 'query' | 'manage'
function App() {
  const [light, theme] = useState(getPref('theme') === 'light')
  const [english, language] = useState(getPref('language') === 'en')
  const [full, focus] = useState(false)
  const [cases, showCases] = useState<CaseItem[]>([])
  const [current, setCase] = useState<CaseItem>()
  const [refCase, setRef] = useState<CaseRef>()
  const [revealed, reveal] = useState(false)
  const masked = !!refCase && refCase.case_id !== demoName && !revealed
  const aliases = useMemo(() => privateView(), [refCase])
  const view = masked ? aliases : original
  const [playing, play] = useState(false)
  const [path, spotlight] = useState<string[]>([])
  const [clock, adjust] = useState<Clock>({})
  const [selection, setSelection] = useState<EventRow>()
  const [result, display] = useState<Result>()
  const [dialog, modal] = useState<DialogName|'studio'|'command'>()
  const open = (name?: DialogName|'studio'|'command') => { play(false); adjust({}); modal(name) }
  const [inspection, inspect] = useState(0)
  const select = (event: EventRow) => {
    play(false)
    spotlight(current => current.length && !current.includes(event.id) ? [] : current)
    setSelection(event)
    inspect(value => value + 1)
  }
  const advance = useCallback((event: EventRow) => {
    spotlight(current => current.length ? [] : current)
    setSelection(event)
  }, [])
  const showPath = (ids: string[]) => {
    play(false)
    spotlight(ids)
    if (ids.length && (!selection || !ids.includes(selection.id))) setSelection(result?.seed)
  }
  const [busy, wait] = useState<Busy>()
  const [error, fail] = useState('')
  const [notice, notify] = useState('')
  const job = useRef(0)
  const t: Translate = (zh, en) => english ? en : zh
  const { trace, query = defaults, seed } = result ?? {}
  const status = {
    manage: t('正在处理案件','Managing case'),
    open: t('打开案件', 'Opening case'), import: t('导入数据', 'Importing data'),
    query: t('查询关联', 'Tracing'), export: t('导出报告', 'Exporting'),
  }
  useEffect(() => {
    document.documentElement.dataset.theme = light ? 'light' : 'dark'
    document.documentElement.lang = english ? 'en' : 'zh-CN'
    writePref('theme', light ? 'light' : 'dark')
    writePref('language', english ? 'en' : 'zh')
  }, [light, english])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !dialog) focus(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [dialog])
  useEffect(() => {
    if (!notice) return
    const timeout = setTimeout(() => notify(''), 7500)
    return () => clearTimeout(timeout)
  }, [notice])

  async function run(kind: Busy, fn: (id: number) => Promise<void>) {
    const id = ++job.current
    wait(kind); open(undefined); fail(''); notify('')
    try { await fn(id) } catch (err) {
      if (id === job.current) {
        const message = err instanceof Error ? err.message : ''
        fail(/^[A-Z0-9_]{1,64}$/.test(message) ? message : 'ENGINE_UNAVAILABLE')
      }
    } finally { if (id === job.current) wait(undefined) }
  }

  const cancel = async () => {
    const id = ++job.current
    try { await call('cancel') } catch { if (id === job.current) fail('CANCEL_FAILED') }
    finally { if (id === job.current) wait(undefined) }
  }

  const runTrace = async (ref: CaseRef, id: number, start: string, params: Params, continuation?: string) => {
    const data: Trace = continuation
      ? await call('continue', { ...ref, run_id: continuation, max_hops: params.max_hops, max_events: params.max_events })
      : await call('trace', { ...ref, seed: start, ...params })
    if (id !== job.current) return
    const event = data.events.find(e => e.id === start)
    if (!event) throw new Error('SEED_NOT_FOUND')
    spotlight([])
    display({ trace: data, seed: event, query: params })
    select(event)
  }

  const activate = async (id: number, name?: string, seedId?: string, sid?: string, saved?: Run) => {
    if(current?.protected&&!current.locked&&name!==current.case_id) {
      await call('lock',{case_id:current.case_id})
      if (id!==job.current) return
      clearLocked()
    }
    const loaded: CaseItem[] = (await call('cases')).cases
    if (id !== job.current) return
    if (!loaded.length && !name) {
      const created = await call('demo')
      if (id === job.current) await activate(id, created.case_id, created.seed)
      return
    }
    const selected = name ? loaded.find(c => c.case_id === name) : loaded.find(c=>!c.locked) || loaded[0]
    if (!selected) throw new Error('CASE_NOT_FOUND')
    const ref = {case_id: selected.case_id, snapshot_id: sid || selected.snapshot_id}
    showCases(loaded); setCase(selected); setRef(ref); reveal(false)
    display(undefined); setSelection(undefined); focus(false); spotlight([])
    if (selected.locked) { setRef(undefined); return }
    if (saved) {
      const data: Trace = await call('rerun', { ...ref, run_id: saved.run_id })
      if (id !== job.current) return
      if (saved.run_id !== data.run_id) throw new Error('SNAPSHOT_CHANGED')
      const event = data.events.find(e => e.id === saved.seed)
      if (!event) throw new Error('SEED_NOT_FOUND')
      const { max_events=300, max_hops=6, strict=false, direction='backward', start, end } = saved
      display({ trace: data, seed: event, query: { max_events, max_hops, strict, direction, start, end } })
      select(event)
      notify(t('已核验历史查询，结果摘要一致。','Historical run verified. Result digest matches.'))
      return
    }
    let start = seedId || ''
    if (!start) {
      const search = await call('search', { ...ref, offset: 0, limit: 1 })
      start = search.events[0]?.id
    }
    if (id === job.current && start) await runTrace(ref, id, start, selected.case_id === demoName ? { ...defaults, max_hops: 7 } : defaults)
  }
  useEffect(() => { void run('open', id => activate(id)) }, [])

  const showDemo = () => run('open', async id => {
    const res = await call('demo')
    if (id === job.current) await activate(id, res.case_id, res.seed)
  })
  const loadCase = (name?: string) => run('open', id => activate(id, name))
  const reopen: CaseActions['reopen'] = (name, sid, saved, event) => run('open', id => activate(id,name,event,sid,saved))
  const clearLocked = () => {
    setCase(prev=>prev&&({...prev,locked:true,count:0,snapshot_id:'',role:undefined,user:undefined}))
    showCases(prev=>prev.map(c=>c.case_id===current?.case_id?{...c,locked:true,count:0,snapshot_id:'',role:undefined,user:undefined}:c))
    display(undefined);setSelection(undefined);setRef(undefined);reveal(false);focus(false);spotlight([]);open()
  }
  useEffect(()=>{
    if(!current?.protected || current.locked)return
    const clear=()=>{++job.current;wait(undefined);clearLocked();fail('');notify('')}
    const expired=(e:Event)=>{if((e as CustomEvent).detail===current.case_id)clear()}
    let timer:number
    const reset=(e?:Event)=>{
      if(e&&(e as CustomEvent).detail!==current.case_id)return
      clearTimeout(timer)
      timer=window.setTimeout(()=>{clear();void call('lock',{case_id:current.case_id}).catch(()=>fail('LOCK_FAILED'))},15*60*1000)
    }
    reset()
    window.addEventListener('tg-lock',expired)
    window.addEventListener('tg-use',reset)
    return ()=>{clearTimeout(timer);window.removeEventListener('tg-lock',expired);window.removeEventListener('tg-use',reset)}
  },[current])
  const managed: CaseActions['managed'] = (method, params) => run('manage', async id => {
    if(method==='lock')clearLocked()
    const res = await call(method,params)
    if (id !== job.current || res.cancelled) return
    if(method==='watch'){
      notify(t('已启动后台跟踪，前往案件管理 → 跟踪查看。','Monitor started. Open Case manager → Jobs to view.')+' #'+res.id)
      return
    }
    if (method==='unlock' || method==='lock' || method==='protect'){
      if(method==='protect')clearLocked()
      await activate(id,params.case_id as string)
      return
    }
    if (method === 'remove') {
      setCase(undefined); setRef(undefined); setSelection(undefined); display(undefined)
      await activate(id)
    }
    if (method === 'restore') await activate(id,params.case_id as string)
    if (id === job.current) notify(method === 'seal' ? t('加密备份已保存。','Encrypted archive saved.') :
      method === 'restore' ? t('案件已恢复。','Case restored.') : t('已删除案件的本地副本。','Managed copies deleted.'))
  })
  const add = (case_id: string, kind: string, clock: ImportOptions) => run('import', async id => {
    const res = await call('import', { case_id, kind, ...clock })
    if (id !== job.current || res.cancelled) return
    const c = res.counts
    await activate(id, res.case_id)
    if (id === job.current) notify(t('快照合计','Snapshot totals') + ' · ' + c.events + t(' 条事件',' events')
      + ' · ' + c.bridges + t(' 条关联',' mappings') + ' · ' + c.duplicates + t(' 条重复',' duplicates')
      + ' · ' + c.rejected + t(' 条拒收', ' rejected') + ' · ' + c.conflicts + t(' 条冲突', ' conflicts'))
  })

  const exportBundle = (options: ExportOptions) => run('export', async id => {
    if (!refCase || !trace) return
    const res = await call('export', { ...refCase, run_id: trace.run_id, ...options })
    if (id === job.current && res.ok) notify(t('已导出脱敏报告', 'Redacted report exported'))
  })
  const rerun = () => run('query', async id => {
    if (!refCase || !trace) return
    const data: Trace = await call('rerun', { ...refCase, run_id: trace.run_id })
    if (id !== job.current) return
    if (data.run_id !== trace.run_id) throw new Error('SNAPSHOT_CHANGED')
    notify(t('已在当前快照重放，结果摘要一致。', 'Replayed on this snapshot. The result digest matches.'))
  })
  const submit = (next: Params, event = seed) => {
    if (!refCase || !event) return
    if (next.start != null && event.lo < next.start || next.end != null && event.hi >= next.end) {
      open(undefined); fail('OUTSIDE_WINDOW'); return
    }
    const resume = seed?.id === event.id && query.direction === next.direction && query.strict === next.strict &&
      query.start === next.start && query.end === next.end && (query.max_hops !== next.max_hops || query.max_events !== next.max_events)
    return run('query', id => runTrace(refCase, id, event.id, next, resume ? trace?.continuation : undefined))
  }
  const restart = (event: EventRow, direction = query.direction) => submit({ ...query, direction }, event)
  const issues = trace?.issues.map(item => item.split(':')[0]) ?? []
  const resetTime = query.start != null || query.end != null
  const errText: Record<string,string> = {
    ARCHIVE_INVALID: t('请核对密码、案件 ID 和归档完整性。','Check the password, original ID and archive integrity.'),
    EXPORT_EXISTS: t('目标目录内已有报告，请选择其他目录。','Report already exists. Choose another folder.'),
    EVIDENCE_CHANGED: t('证据已变化，已阻止此次操作。','Evidence changed. Operation stopped.'),
    OUTSIDE_WINDOW: t('查询窗口不包含起点，请调整时间。', 'Adjust the time window to include the seed.'),
    ENGINE_UNAVAILABLE: t('引擎不可用，请检查本地运行环境。', 'Check your local engine and try again.'),
    SNAPSHOT_CHANGED: t('案件已有新快照，请重新打开。', 'The snapshot has changed. Reopen the case.'),
  }
  const DialogDesk=dialog==='command'?CommandCenter:Studio
  return <main className={full ? 'full' : ''}>
    <header>
      <Brand />
      <span className="divider" />
      <button className="caseButton" data-action="cases" onClick={() => open('cases')} title={t('切换案件', 'Switch cases')}>
        <FolderOpen/><strong>{current?.case_id || t('本地案件','Local cases')}</strong>
        {current?.case_id === demoName && <span className="badge">{t('合成演示','Synthetic')}</span>}
        {refCase && current && refCase.snapshot_id !== current.snapshot_id && <span className="warning">{t('历史快照','History')}</span>}
        <ChevronDown/>
      </button>
      <div className="flex" />
      {current?.protected && !current.locked && <button className="icon" data-action="lock" title={t('锁定案件','Lock case')+' · '+current.role}
        onClick={()=>managed('lock',{case_id:current.case_id})}><Lock/></button>}
      {refCase && refCase.case_id !== demoName && current?.role!=='viewer' && <button className="language" data-action="privacy"
        aria-pressed={revealed} onClick={() => {play(false);reveal(!revealed)}}>
        {masked ? <Eye/> : <EyeOff/>}
        {masked ? t('本地显示原值', 'Reveal locally') : t('恢复脱敏', 'Mask values')}
      </button>}
      <button className="language" title={english ? '切换为中文' : 'English'} data-action="language"
        onClick={() => language(!english)}><Globe2/>{english ? '中文' : 'EN'}</button>
      <AccessibilityMenu t={t} pause={()=>play(false)}/>
      <button className="icon" data-action="theme" title={light ? t('深色模式','Dark mode') : t('浅色模式','Light mode')}
        onClick={() => theme(!light)}>{light ? <Moon/> : <Sun/>}</button>
      <span className="divider" />
      <button className="outline" data-action="import" onClick={() => open('import')}><FileUp/>{t('导入数据','Import')}</button>
      <button className="primary" data-action="export" disabled={!trace || current?.role==='viewer'} onClick={() => open('export')}>
        <Download/>{t('导出报告','Export report')}
      </button>
    </header>
    <nav aria-label={t('调查操作','Investigation controls')}>
      <div className="origin"><Crosshair size={16}/><span>{t('查询起点','Seed')}</span>
        <button title={seed && view(seed).id} className="mono" disabled={!seed} onClick={() => seed && select(seed)}>{seed ? abbreviated(view(seed).origin_id) : '—'}</button>
      </div>
      <span className="divider"/>
      <div className="segment">
        <button data-action="backward" aria-pressed={query.direction === 'backward'} disabled={!seed}
          onClick={() => submit({ ...query, direction: 'backward' })}><ArrowLeft/>{t('反向溯源','Backward')}</button>
        <button data-action="forward" aria-pressed={query.direction === 'forward'} disabled={!seed}
          onClick={() => submit({ ...query, direction: 'forward' })}>{t('正向追踪','Forward')}<ArrowRight/></button>
      </div>
      <div className="flex"/>
      <button data-action="command" className="outline commandButton" aria-label={t('调查指挥中心','Command center')}
        title={t('调查指挥中心','Command center')+' · Alt+C'} aria-haspopup="dialog" aria-keyshortcuts="Alt+C" disabled={!trace} onClick={()=>open('command')}>
        <Crosshair/><span>{t('指挥中心','Command')}</span></button>
      <button data-action="studio" className="outline studioButton" aria-haspopup="dialog" aria-keyshortcuts="Alt+W" disabled={!trace} onClick={()=>open('studio')}>
        <FlaskConical/>{t('调查工作台','Workbench')}</button>
      <button data-action="strict"  className="strict" role="switch" aria-checked={query.strict} disabled={!seed}
        title={t('开启后排除可能依赖，只保留观察和规则推导', 'Exclude candidate relationships')}
        onClick={() => submit({ ...query, strict: !query.strict })}>
        <span className="switch"/>{t('严格视图','Strict view')}<CircleHelp/>
      </button>
      <span className="divider"/>
      <button data-action="limits" className={'limits ' + (resetTime ? 'linked' : '')} onClick={() => open('limits')} disabled={!seed}>
        <SlidersHorizontal/>{query.max_hops} {t('跳','hops')} · {query.max_events} {t('事件','events')}
      </button>
    </nav>
    <div className="workspace">
      {refCase && !full && <Timeline view={view} key={JSON.stringify([refCase, masked])} refCase={refCase} active={selection} seed={seed?.id} trace={trace}
        t={t} restart={restart} select={select}/>}
      {trace && seed ? <Graph locked={current?.role==='viewer'} key={trace.run_id} path={path} spotlight={showPath}
        playing={playing} play={play} onStep={advance} view={view} trace={trace} seed={seed.id} active={selection?.id} t={t} full={full}
        select={select} restart={restart} toggle={() => focus(!full)} expand={() => open('limits')} /> :
        <div className="placeholder">
          {!busy && current?.locked && <Login key={current.case_id} t={t} selected={current} managed={managed}/>}
          {!busy && !current?.locked && <>
            <Database size={38}/>
            <h2>{t('暂无事件关系图','No event graph yet')}</h2>
            <p>{t('导入事件数据，或从时间线选择查询起点。','Import a file or trace from a timeline event.')}</p>
            <button className="outline" onClick={showDemo}><Play/>{t('打开合成演示','Open demo')}</button>
          </>}
        </div>}
      {refCase && !full && <Investigation key={JSON.stringify([refCase,trace?.run_id,masked,english])}
        refCase={refCase} cases={cases} active={selection} inspection={inspection} t={t} seed={seed} trace={trace} view={view}
        select={select} restart={restart} masked={masked} playing={playing} path={path} spotlight={showPath}
        openEvent={(name,sid,event)=>reopen(name,sid,undefined,event)}
        correction={values => {play(false);adjust(values);modal('import')}}/>}
    </div>
    <footer>
      <span className="connectedStatus"><HardDrive/>{t('本地离线','Local only')}</span>
      <span className="divider"/>
      <span className="snap mono" title={refCase?.snapshot_id}>{t('快照','Snapshot')} {refCase?.snapshot_id.slice(0,10) || '—'}</span>
      {trace && <span className="mono" title={trace.run_id}>{t('查询','Run')} {trace.run_id.slice(0,8)}</span>}
      {trace && <button className="replay" data-action="rerun" onClick={rerun}>
        <RotateCcw/>{t('重放核验', 'Verify replay')}
      </button>}
      <div className="flex"/>
      {!!trace?.boundaries?.length && <span className="warning">
        <AlertCircle/>{trace.boundaries.length} {t('条跨界记录', 'time boundary records')}
      </span>}
      {!!issues.length && <button className="warning" title={issues.join('\n')} onClick={() => notify(issues.slice(0, 5).join(' · '))}>
        <AlertCircle/>{issues.length} {t('项待核查', 'unresolved')}
      </button>}
      <span className="footHint"><ShieldCheck/>{t('关联不代表内容来源已证实','A link does not prove content origin')}</span>
    </footer>
    {(dialog==='studio'||dialog==='command') && refCase && trace && seed && current && <Modal title={dialog==='command'?t('调查指挥中心','Investigation command center'):t('调查工作台','Investigation workbench')} close={()=>open()}>
      <Suspense fallback={<div className="busy" role="status"><Loader2 className="spin"/>{t('载入工作台','Loading workbench')}</div>}>
      <DialogDesk openRun={saved=>reopen(refCase.case_id,saved.snapshot_id,saved)} key={JSON.stringify([trace.run_id,masked])} {...{refCase,current,cases,trace,seed,query,view,masked,t}} active={selection||seed} inspect={id=>{
        const event=trace.events.find(row=>row.id===id)
        if(event){select(event);open()}
        else reopen(refCase.case_id,refCase.snapshot_id,undefined,id)
      }}/></Suspense>
    </Modal>}
    {dialog && dialog!=='studio' && dialog!=='command' && <Dialogs runId={trace?.run_id} eventId={selection?.id} name={dialog} cases={cases} current={refCase} path={path} clock={clock} t={t} query={query} truncated={!!trace?.continuation}
      close={() => open(undefined)} apply={params => submit(params)} reopen={reopen} managed={managed} demo={showDemo} add={add} confirmExport={exportBundle}/>}
    {busy && <div className="veil">
      <div className="busy" role="status"><Loader2 className="spin"/>{status[busy]}…
        {(busy === 'import' || busy === 'query') && <button onClick={cancel}>{t('取消','Cancel')}</button>}
      </div>
    </div>}
    {(notice || error) && <div role="alert" className={'toast ' + (error ? 'error' : '')}>
      {error ? <AlertCircle/> : <CheckCircle2/>}
      <span>{error ? (Object.hasOwn(errText, error) ? errText[error] : t('操作失败','Operation failed') + ' · ' + error) : notice}</span>
      {error && <button onClick={() => loadCase(current?.case_id)}>{t('重新打开','Reopen')}</button>}
      <button className="icon" onClick={() => { fail(''); notify('') }} aria-label="×"><X/></button>
    </div>}
  </main>
}

createRoot(document.getElementById('root')!).render((window as Window & {__TG_WALL__?:boolean}).__TG_WALL__?<Monitor/>:<App/>)
