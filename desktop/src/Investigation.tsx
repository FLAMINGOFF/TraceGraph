import { useEffect, useRef, useState } from 'react'
import {
  Activity, ArrowRight, ArrowUpRight, ChevronRight, Clock3, FileSearch, FlaskConical,
  GitCompareArrows, Loader2, MessageSquareText, Route, ScanSearch, Send, SlidersHorizontal,
} from 'lucide-react'
import { call } from './bridge'
import { Inspector } from './Panels'
import {
  Analysis, CaseItem, CaseRef, Clock, EventRow, Finding, Scan, Trace, Translate, View, abbreviated,
  codeOf, eventTitle, opInfo, relation, time, utc,
} from './model'

type Props = {
  refCase: CaseRef; active?: EventRow; seed?: EventRow; trace?: Trace; view: View
  t: Translate; masked: boolean; cases: CaseItem[]; playing: boolean; inspection: number
  select: (e: EventRow) => void; restart: (event: EventRow, direction?: 'forward' | 'backward') => void
  spotlight: (ids: string[]) => void; path: string[]; openEvent: (name: string, sid: string, event: string) => void
  correction: (clock: Clock) => void
}
type Tab = 'evidence' | 'analysis' | 'compare' | 'ask'
type Tools = Props & {
  trace: Trace; lookup: Map<string,EventRow>; inspect: (id: string) => void
  request: {case_id: string; snapshot_id: string; run_id: string}
}

export default function Investigation(props: Props) {
  const { trace, t, view, masked, refCase, active, playing, seed, select, restart } = props
  const [tab, display] = useState<Tab>('evidence')
  useEffect(() => display('evidence'), [props.inspection])
  const [opened, visit] = useState(new Set<Tab>())
  const lookup = new Map([...(trace?.events || []), ...(trace?.context || [])].map(e=>[e.id,e]))
  const inspect = (id: string) => {
    const event = lookup.get(id)
    if (event) select(event)
    else props.openEvent(refCase.case_id,refCase.snapshot_id,id)
  }
  const tools = trace ? {...props, trace, lookup, inspect, request: {...refCase,run_id:trace.run_id}} : null
  const tabs = [
    ['evidence',FileSearch,t('证据','Evidence')],['analysis',ScanSearch,t('分析','Analysis')],
    ['compare',GitCompareArrows,t('跨案','Compare')],['ask',MessageSquareText,t('助手','Ask')],
  ] as const
  return <aside className="dock">
    <div className="dockTabs">{tabs.map(([id,Icon,label]) => <button key={id} aria-pressed={tab===id}
      data-action={'tab-'+id} disabled={!trace && id!=='evidence'}
      onClick={() => { display(id); visit(new Set([...opened,id])) }}><Icon/>{label}</button>)}</div>
    {tab === 'evidence' && <Inspector {...{view, masked, refCase, active, trace, select, restart, t, playing}}
      key={active?.id} seed={seed?.id}/>}
    {tools && opened.has('analysis') && <div hidden={tab !== 'analysis'} className="dockPane"><Review {...tools}/></div>}
    {tools && opened.has('compare') && <div hidden={tab !== 'compare'} className="dockPane"><Compare {...tools}/></div>}
    {tools && opened.has('ask') && <div hidden={tab !== 'ask'} className="dockPane"><Assistant {...tools}/></div>}
  </aside>
}

function reasonLabel(code: string, t: Translate) {
  const labels: Record<string,string> = {
    rule_match:t('命中规则','Rule hit'), rare_operation:t('低频动作','Rare action'),
    burst:t('短时突增','Burst'), graph_hub:t('多重关联','Hub'), unresolved:t('身份或时序存疑','Unresolved'),
    baseline_limited:t('样本较少','Sparse baseline'), gnn_novelty:t('图结构异常','Graph novelty'),
    ordinary:t('常规','Typical'), uncertain_interval:t('时间区间不确定','Uncertain time'),
  }
  return labels[code] ?? relation(code,t)
}

const ruleExample = `title: Local review
logsource:
  product: ecar
detection:
  selection:
    op: read
  condition: selection
level: low`
type Calibration = { observed_us: number; reference_us: number }
type Config = { rules?:string; gnn:boolean; anchors?:Calibration[] }
type Mode = 'alerts'|'paths'|'priority'|'settings'

function parseAnchors(text:string) {
  if (!text.trim()) return undefined
  const rows = text.trim().split(/\r?\n/)
  if (rows.length > 64) throw Error('TOO_MANY_ANCHORS')
  return rows.map(row => {
    const parts = row.trim().split(/[,\s]+/)
    if (parts.length !== 2 || parts.some(part => !/^-?\d+$/.test(part) || !Number.isSafeInteger(Number(part)))) {
      throw Error('INVALID_ANCHORS')
    }
    return { observed_us: Number(parts[0]), reference_us: Number(parts[1]) }
  })
}

function Review({ trace, seed, t, request, lookup, view, inspect, spotlight, path, correction }: Tools) {
  const [mode, choose] = useState<Mode>('alerts')
  const [result, show] = useState<Analysis>()
  const [scan, list] = useState<Scan>()
  const [config, setConfig] = useState<Config>({gnn:false})
  const [busy, wait] = useState(false)
  const [error, fail] = useState('')
  const [rules, edit] = useState('')
  const [gnn, model] = useState(false)
  const [anchors, calibrate] = useState('')
  const generation = useRef(0)

  async function apply(settings:Config, page?:number) {
    const current = ++generation.current
    wait(true); fail('')
    try {
      if (page != null) {
        const data:Scan = await call('scan', {case_id:request.case_id, snapshot_id:request.snapshot_id,
          rules: settings.rules, offset:page, limit:1000})
        if (current === generation.current) list(data)
      } else {
        const data:Analysis = await call('analyze', {...request,...settings})
        if (current === generation.current) {
          list(undefined); show(data); setConfig(settings)
          if (mode === 'settings' && !data.calibration) choose('alerts')
        }
      }
    } catch (error) {
      if (current === generation.current) fail(codeOf(error))
    } finally {
      if (current === generation.current) wait(false)
    }
  }
  useEffect(() => {
    void apply(config)
    return () => { generation.current++ }
  }, [])

  const renderFinding = (f:Finding, i:number) => {
    const event = lookup.get(f.event_id)
    const levels: Record<string,string> = { informational:t('提示','Info'),low:t('低','Low'),
      medium:t('中','Medium'),high:t('高','High'),critical:t('严重','Critical') }
    const names: Record<string,string> = {
      'tg-egress':t('观察到网络发送',f.title),
      'tg-security-log':t('Windows 安全日志已清除',f.title),
      'tg-task':t('创建了计划任务',f.title),
      'tg-eve':t('观察到 Suricata 告警',f.title),
    }
    return <button className="detection" key={i} onClick={() => inspect(f.event_id)} data-action="finding">
      <span className="severityLine"><b className={'severity '+f.level}>{levels[f.level] || f.level}</b>
        {f.techniques.map(tag=><code key={tag}>{tag}</code>)}<span className="flex"/><ChevronRight/></span>
      <strong>{!config.rules && Object.hasOwn(names, f.rule_id) ? names[f.rule_id] : f.title}</strong>
      <small>{event ? time(event.t) + '  ·  ' + abbreviated(view(event).origin_id) :
        t('在快照中打开事件','Trace this snapshot event')}</small>
    </button>
  }
  const label = (id:string) => lookup.has(id) ? abbreviated(eventTitle(view(lookup.get(id)!)),19) : '—'
  const modes = [
    ['alerts',t('检测','Hits')],['paths',t('路径','Paths')],['priority',t('复核','Rank')],['settings',t('配置','Setup')],
  ] as const
  const hits = scan?.findings ?? result?.findings ?? []
  return <>
    <div className="paneHeading"><Activity/>{t('调查分析','Investigation')}
      <div className="flex"/>{busy ? <Loader2 className="spin"/> : <span className="badge">{config.rules ? t('自定义','Custom') : t('内置规则','Built-in')}</span>}
    </div>
    <div className="segment tabs reviewTabs">{modes.map(([id,name]) =>
      <button aria-pressed={mode===id} key={id} data-action={'analysis-'+id} onClick={()=>choose(id)}>
        {id==='settings' && <SlidersHorizontal/>}{name}
      </button>)}</div>
    {error && <p className="warning" role="alert">{error}</p>}
    {(trace.truncated || result?.truncated) && <p className="warning">
      {t('当前图或分析已截断，请结合查询范围复核。','Graph or analysis truncated. Review the selected scope.')}
    </p>}
    {mode === 'settings' && <form className="setup" onSubmit={e=>{
      e.preventDefault()
      try { void apply({gnn,rules:rules.trim()?rules:undefined,anchors:parseAnchors(anchors)}) }
      catch(err) { fail(codeOf(err)) }
    }}>
      <label className="tick"><input type="checkbox" data-action="gnn" checked={gnn} onChange={e=>model(e.target.checked)} />
        {t('启用 GNN 辅助排序','GNN ranking')}</label>
      <p className="muted">{t('模型在合成场景上训练。分数仅提示复核顺序。','Trained on synthetic data. Scores only suggest review order.')}</p>
      <label>{t('自定义 Sigma 规则 · YAML 子集','Custom Sigma rule · YAML subset')}
        <textarea className="mono" data-action="rules" rows={7} value={rules} onChange={e=>edit(e.target.value)} maxLength={65536}
          placeholder={t('留空使用内置规则','Leave blank for built-in rules')} spellCheck={false}/>
      </label>
      <div className="miniTools">
        <button type="button" className="linked" data-action="example-rule" onClick={()=>edit(ruleExample)}>{t('载入示例','Load example')}</button>
        <button type="button" onClick={()=>edit('')}>{t('清空','Clear')}</button>
      </div>
      <h3><Clock3 size={15}/>{t('时钟校正建议','Clock calibration')}</h3>
      <label>{t('同一来源的观测时间与参考时间，每行一对 UTC 微秒值。','Observed and reference UTC microseconds, one pair per line from one source.')}
        <textarea data-action="anchors" className="mono" value={anchors} onChange={e=>calibrate(e.target.value)}
          maxLength={4000} rows={3} placeholder="1000000, 1000100" spellCheck={false}/>
      </label>
      <button className="primary" data-action="apply-analysis" disabled={busy}>{t('重新分析','Reanalyze')}</button>
      {result?.calibration && <div className="calibration">
        <p>{result.calibration.count} {t('个锚点','anchors')}</p>
        <strong className="mono">{result.calibration.offset_us} μs ± {result.calibration.uncertainty_us} μs</strong>
        <p className="muted">{t('只作为下次导入建议，不改变当前快照。','For a new import only. Current snapshot stays unchanged.')}</p>
        <button type="button" className="outline" data-action="apply-clock" onClick={()=>{
          const {offset_us,uncertainty_us}=result.calibration!
          correction({offset_us,uncertainty_us})
        }}>{t('用于新导入','Use for import')}<ArrowRight/></button>
      </div>}
    </form>}
    {mode === 'alerts' && result && <>
      <div className="metrics">
        <div><strong>{hits.length}</strong><small>{t('命中','Hits')}</small></div>
        <div><strong>{scan?.scanned ?? trace.events.length}</strong><small>{scan?t('本页记录','Scanned'):t('图内事件','Events')}</small></div>
        <div><strong>{new Set(hits.flatMap(f=>f.techniques)).size}</strong><small>ATT&amp;CK</small></div>
      </div>
      <div className="scopeTools">
        <button data-action="scan" disabled={busy} className="outline" onClick={()=>scan ? list(undefined) : apply(config,0)}>
          <ScanSearch/>{scan?t('返回当前图','Current graph'):t('分批扫描快照','Scan snapshot')}
        </button>
        {scan?.next_offset != null && <button data-action="scan-next" className="outline" disabled={busy}
          onClick={()=>apply(config,scan.next_offset!)}>{t('下一批','Next batch')}</button>}
      </div>
      {scan && <p className="muted">{scan.next_offset == null ?
        t('已到快照末尾，仅显示本批结果。','End of snapshot. Showing this batch only.') :
        t('仅显示本批结果，后续尚未扫描。','This batch only. More records remain.')}</p>}
      <h3>{t('规则命中','Rule matches')}</h3>
      {hits.length===0 && <p className="muted">{t('当前范围内没有命中。','No matches in this scope.')}</p>}
      {hits.map(renderFinding)}
      <p className="muted disclaimer">{t('规则命中和 ATT&CK 标注是调查线索，需核对原始证据。','Rule hits and ATT&CK tags are leads. Verify against the source records.')}</p>
    </>}
    {mode === 'paths' && result && <>
      <h3><Route size={15}/>{t('关联路径','Paths')}<span className="count">{result.paths.length}</span></h3>
      {!result.paths.length && <p className="muted">{t('当前图中没有可选路径。','No paths in this trace.')}</p>}
      {result.paths.map(({event_ids:ids,score,candidates},i)=>{
        const on = path.length===ids.length && path.every((id,i)=>id===ids[i])
        return <button key={i} data-action="choose-path" className="detection" aria-pressed={on}
          disabled={!seed || !ids.includes(seed.id)} onClick={()=>spotlight(on?[]:ids)}>
          <span className="severityLine">{t('支持度','Support')} {score}/100<span className="flex"/>
            {on && <span className="badge">{t('已选','Focused')}</span>}</span>
          <strong>{label(ids[0])} → {label(ids.at(-1)!)}</strong>
          <small>{ids.length} {t('个事件','events')} · {candidates} {t('条候选边','candidates')}</small>
        </button>
      })}
      <p className="muted">{t('路径支持度反映各段关联的依据强弱，不代表攻击概率。选定路径后可单独导出。','Support reflects link evidence, not attack probability. A focused path can be exported separately.')}</p>
      <h3>{t('关联边评分','Edge scores')}</h3>
      {result.edge_scores.map((edge,i)=><button key={i} className="lineItem" onClick={()=>inspect(edge.dst)}>
        <span>{relation(edge.kind,t)}<small>{label(edge.src)} → {label(edge.dst)}</small>
          <small>{edge.reasons.map(r=>reasonLabel(r,t)).join(' · ')}</small></span>
        <b>{edge.score}</b><ChevronRight/>
      </button>)}
      <details><summary>{t('动作分组','Action groups')} · {result.groups.length}</summary>
        {result.groups.map((g,i)=><div key={i} className="cluster"><h3>{opInfo(g.op,t).label} · {g.event_ids.length}</h3>
          {g.event_ids.map(id=><button key={id} onClick={()=>inspect(id)}>{label(id)}</button>)}</div>)}
      </details>
    </>}
    {mode === 'priority' && result && <>
      <h3><FlaskConical size={15}/>{t('复核优先级','Review priority')}</h3>
      <p className="muted">{result.model ? 'GNN · '+result.model :
        t('基于行为基线和规则。可在配置中启用 GNN。','Behavior and rules. Enable GNN in setup.')}</p>
      {result.ranking.map(({event_id:id,score,reasons,gnn_score},i)=>
        <button className="lineItem ranked" key={i} data-action="ranked" onClick={()=>inspect(id)}>
          <b className="rankScore">{score}</b><span>{label(id)}
            <small>{reasons.map(r=>reasonLabel(r,t)).join(' · ')}</small>
            {gnn_score!=null && <small>GNN · {gnn_score}</small>}</span>
          <ChevronRight/>
        </button>)}
    </>}
  </>
}

type Matches = { matches:{event_id:string;other_event_id:string;kind:string;t:number}[];truncated:boolean;other_snapshot_id:string }
function Compare({ cases, request, t, lookup, view, inspect, openEvent }:Tools) {
  const others = cases.filter(c=>!c.locked && c.case_id!==request.case_id)
  const [name, other] = useState(others[0]?.case_id || '')
  const [result, show] = useState<Matches>()
  const [busy, wait] = useState(false)
  const [error, fail] = useState('')
  const compare = async () => {
    wait(true); fail(''); show(undefined)
    try { show(await call('compare',{...request,other_case_id:name})) }
    catch(err) { fail(codeOf(err)) }
    finally {wait(false)}
  }
  const types: Record<string,string> = {host:t('主机','Host'),actor:t('执行实体','Actor'),object:t('对象','Object')}
  return <>
    <div className="paneHeading"><GitCompareArrows/>{t('跨案件对照','Compare cases')}</div>
    <p className="muted">{t('将当前查询与另一案件的最新快照比对。匹配仅表示标识重合，不产生跨案件连边。','Check this trace against another case’s latest snapshot. Shared identifiers do not create links.')}</p>
    {others.length === 0 ? <p className="empty">{t('请先导入另一个案件。','Import a second case to compare.')}</p> :
      <form onSubmit={e=>{ e.preventDefault();void compare() }}>
        <label>{t('对照案件','Compare with')}
          <select disabled={busy} data-action="other-case" value={name} onChange={e=>{other(e.target.value);show(undefined);fail('')}}>
            {others.map(c=><option key={c.case_id} value={c.case_id}>{c.case_id}</option>)}
          </select></label>
        <button className="primary" disabled={busy} data-action="compare">{busy?<Loader2 className="spin"/>:<ScanSearch/>}{t('比对实体','Compare entities')}</button>
      </form>}
    {error && <p className="warning">{error}</p>}
    {result && <>
      <h3>{t('匹配结果','Matches')}<span className="count">{result.matches.length}</span></h3>
      {result.truncated && <p className="warning">{t('匹配结果已截断','Matches truncated')}</p>}
      {result.matches.length===0 && <p className="muted">{t('没有共同标识','No shared identifiers')}</p>}
      {result.matches.map((m,i)=>{
        const e = lookup.get(m.event_id)
        return <div className="snapRow" key={i}>
          <button className="lineItem" onClick={()=>inspect(m.event_id)}>
            <span>{types[m.kind]} · {e && abbreviated(view(e).origin_id)}
              <small>{utc(m.t).slice(0,19)} UTC</small></span>
          </button>
          <button className="icon" title={t('切换到对照案件','Open in other case')} data-action="open-other"
            onClick={()=>openEvent(name,result.other_snapshot_id,m.other_event_id)}><ArrowUpRight/></button>
        </div>
      })}
    </>}
  </>
}

type Reply = { answer:string; citations:string[]; mode:'offline'|'local'; available:boolean
  brief?:{zh:string;en:string}; gaps?:string[]; scope?:{truncated:boolean;total:number}
  timeline?:{event_id:string;t:number;op:string}[] }
function Assistant({ request, t, lookup, view, inspect, masked }:Tools) {
  const [wide,scope] = useState(false)
  const [question, edit] = useState('')
  const [model, enable] = useState(false)
  const [busy, wait] = useState(false)
  const [error, fail] = useState('')
  const [reply, answer] = useState<(Reply & { asked:string; requestedModel:boolean })>()
  const ask = async () => {
    wait(true); fail(''); answer(undefined)
    try {
      const asked = question.trim()
      const requestedModel = model && !masked
      const result: Reply = await call('ask',{...request,snapshot_search:wide,question:asked,language:t('zh','en'),model:requestedModel})
      answer({...result, asked, requestedModel})
    } catch(err) { fail(codeOf(err)) }
    finally {wait(false)}
  }
  return <>
    <div className="paneHeading"><MessageSquareText/>{t('本地调查助手','Local assistant')}</div>
    <div className="segment tabs">
      <button aria-pressed={!wide} disabled={busy} onClick={()=>{scope(false);answer(undefined)}}>{t('当前查询','This run')}</button>
      <button aria-pressed={wide} disabled={busy} data-action="ask-wide" onClick={()=>{scope(true);answer(undefined)}}>{t('整个快照','Snapshot')}</button>
    </div>
    <p className="muted">{t('可指定 UTC 时间，如“2026-03-18 10:00-10:15”。点击引文核查证据。','Include a UTC window, e.g. 2026-03-18 10:00-10:15. Follow citations to verify.')}</p>
    <form onSubmit={e=>{e.preventDefault();if (question.trim()) void ask()}}>
      <label>{t('你的问题','Ask a question')}
        <textarea rows={3} required maxLength={500} data-action="question" value={question} onChange={e=>edit(e.target.value)}
          placeholder={t('哪些关系最需要核实？','What evidence needs review?')}/>
      </label>
      <div className="suggestions">{[t('概述当前查询','Summarize this timeline'),t('有哪些网络事件？','Show network events'),t('哪些关系不确定？','Which links are uncertain?')].map((q,i)=>
        <button key={i} data-action={'question-'+i} type="button" onClick={()=>edit(q)}>{q}</button>)}</div>
      <label className="tick"><input type="checkbox" checked={model&&!masked} disabled={masked} onChange={e=>enable(e.target.checked)}/>
        {t('使用本地模型识别问题类型','Classify questions with a local model')}</label>
      <p className="muted">{masked?t('如需使用本地模型，请先允许本地显示原值。','Reveal locally to enable model assistance.') :
        model?t('只将问题发送至本机 Ollama，不发送日志。请勿输入敏感值。','Only the question goes to local Ollama. Omit sensitive details.') :
        t('使用内置离线问答，无需模型。','Built-in offline answers. No model required.')}</p>
      <button className="primary" data-action="ask" disabled={busy || !question.trim()}>
        {busy?<Loader2 className="spin"/>:<Send/>}{t('提问','Ask')}</button>
    </form>
    {error && <p className="warning">{error}</p>}
    {reply && <div className="response" aria-live="polite">
      <span className="badge">{reply.mode==='local'?t('本地模型分类','Local model classification'):t('内置回答','Built-in answer')}</span>
      <h3>{reply.asked}</h3>
      {reply.requestedModel && reply.mode !== 'local' && <p className="warning">{t('未连接模型，已使用内置回答。','Model unavailable. Showing a built-in answer.')}</p>}
      <p className="answer">{reply.answer}</p>
      {reply.brief && <details className="clock"><summary>{t('调查简报','Investigation brief')} · {reply.scope?.total}</summary>
        <p>{t(reply.brief.zh,reply.brief.en)}</p>
        {reply.scope?.truncated && <p className="warning">{t('结果已截断','Results truncated')}</p>}
        {reply.gaps?.length ? <small className="warning">{t('证据缺口','Evidence gaps')} · {reply.gaps.join(' · ')}</small>:null}
        {reply.timeline?.map((row,i)=><button key={i} className="lineItem" onClick={()=>inspect(row.event_id)}>
          {opInfo(row.op,t).label}<small>{time(row.t)} UTC</small><ChevronRight/>
        </button>)}
      </details>}
      <h3>{t('引用证据','Citations')}</h3>
      {reply.citations.map((id,i)=>{
        const e = lookup.get(id)
        if (!e) return <button key={i} className="lineItem" data-action="citation" onClick={()=>inspect(id)}>
          <b className="rankScore">{i+1}</b>{t('查看快照事件','Inspect snapshot event')}<ChevronRight/></button>
        return <button data-action="citation"  key={i} className="lineItem" onClick={()=>inspect(id)}>
          <b className="rankScore">{i+1}</b><span>{abbreviated(eventTitle(view(e)))}<small>{time(e.t)} UTC</small></span>
          <ChevronRight/>
        </button>
      })}
    </div>}
  </>
}
