import {useEffect, useState} from 'react'
import {Activity, ArrowRight, ChevronRight, CircleHelp, CloudCog, FileSearch, GitBranch, ListChecks, Minus, Play, Plus, ScanLine} from 'lucide-react'
import {Metrics, ReferenceList, Status, Tools, labels, pinned, useRequest} from './Desk'
import {Translate, time, utc} from './model'

type Finding={type?:string;count?:number;code:string;detail:string;refs:string[]}
type Source={kind:string;source:string;events:number;start:number;end:number;gaps:number;threshold_us:number|null}
type Coverage={events:number;quality:number;gaps:number;conflicts:number;sources:Source[];findings:Finding[]
  components:Record<string,number>;hypotheses:{check:string;refs:string[]}[]
  silence:number;tested_intervals:number;unknown_cadence:number}
type Sensitivity={
  persistence:number;emissions:Record<string,[number,number]>;events:number;retained:number;prior:number;loss:number;posterior:number;intervened:number;interval:[number,number];samples:number;stability:number;summary:string
  evolution:{t:number;posterior:number;signal:string}[]
  influence:{event_id:string;delta:number}[]
}
type Response={
  steps:{name:string;detail:string;refs:string[]}[];answer:string;citations:string[]
  documents:{title:string;excerpt:string}[];review:Finding[];checks:{model:string;status:string}[]
}
type Inventory={
  events:number;resources:number;principals:number;providers:string[]
  timeline:{event_id:string;t:number;provider:string;scope:string;action:string;resource:string;principal:string;image:string;state:string}[]
  boundary:number;uncertain:number;inventory:{resource:string;state:string;event_id:string}[]
  changes:{resource:string;before:string;after:string;event_id:string}[]
  correlations:{reason:string;refs:string[]}[]
}
type Packet={coverage:Coverage;causal:Sensitivity;agent:Response;cloud:Inventory;limited:boolean}
const percent=(v:number)=>Number.isFinite(v)?(v*100).toFixed(1)+'%':'—'
const bound=(n:number,lo=0,hi=1)=>Math.min(hi,Math.max(lo,n))

function useAnalysis(p:Tools,section:keyof Omit<Packet,'limited'>,auto=false){
  const req=useRequest<Packet>()
  const run=(params:Record<string,unknown>={})=>req.run('insight',{
    ...pinned(p),section,language:p.t('zh','en'),masked:p.masked,...params,
  })
  useEffect(()=>{if(auto)void run()},[section,p.trace.run_id,p.masked])
  return {...req,run}
}
function Loading({req,t}:{req:ReturnType<typeof useAnalysis>;t:Translate}){
  return <div aria-live="polite" className="v4Loading">
    <Status {...req}/>
    {req.pending&&<span>{t('正在本机分析…','Analysing locally…')}</span>}
    {req.data?.limited&&<span className="warning">{t('已达到分析范围限制，结果只覆盖部分记录。','Limited scope. Results cover a subset of records.')}</span>}
  </div>
}
function Notes({items,p}:{items:Finding[];p:Tools}){
  const label=labels(p)
  const kind=(key:string)=>new Map([
    ['silence',p.t('来源空档','Silence')],['gap',p.t('证据缺口','Gap')],
    ['conflict',p.t('冲突','Conflict')],['scope',p.t('范围','Scope')],
  ]).get(key)??key
  return <div className="v4Notes">
    {items.map((r,i)=><div key={i} className="v4Note">
      <div className="inline"><FileSearch size={15}/><code>{r.code}</code>{r.type&&<small>{kind(r.type)}</small>}{r.count!=null&&<small>× {r.count}</small>}</div>
      <p>{r.detail}</p>
      <ReferenceList ids={r.refs} p={p} label={label}/>
    </div>)}
  </div>
}

export function Quality(p:Tools){
  const {t}=p,req=useAnalysis(p,'coverage',true),data=req.data?.coverage
  const [type,choose]=useState(''),[threshold,configure]=useState(''),[applied,record]=useState('')
  const label=labels(p)
  const measures=new Map([
    ['observations',t('图内完整性','Graph completeness')],['ingestion',t('解析','Ingestion')],['scope',t('查询范围','Scope')],
    ['cadence',t('采集节奏','Cadence')],['non_candidate',t('非候选边','Non-candidates')],
  ])
  const missing=new Map([
    ['write',t('此前写入','Earlier write')],['mapping',t('映射关系','Mapping')],
    ['process',t('进程实例','Process identity')],['sensor',t('传感器观测','Sensor observation')],
  ])
  const refresh=async()=>{
    const r=await req.run(threshold?{gap_us:Number(threshold)}:{})
    if(r){choose('');record(threshold)}
  }
  const types=Array.from(new Set(data?.findings.map(r=>r.type||r.code)))
  const findings=data?.findings.filter(r=>!type||(r.type||r.code)===type)??[]
  const times=data?.sources.flatMap(r=>[r.start,r.end]).filter(Number.isFinite)??[]
  const lo=Math.min(...times),hi=Math.max(...times)
  const pos=(x:number)=>hi===lo?0:bound((x-lo)/(hi-lo))*100
  return <>
    <p className="muted">{t('分别核查快照解析、查询时间窗的来源空档及图内矛盾。观测间隔是复核线索，不能单独证明数据丢失。',
      'Check ingestion across the snapshot, source gaps in the window and conflicts in the graph. Time between observations alone does not establish data loss.')}</p>
    <Loading req={req} t={t}/>
    {req.error&&<button className="outline" onClick={()=>void refresh()}>{t('重试','Retry')}</button>}
    {data&&<div data-testid="quality">
      <div className="v4Summary">
        <div className="v4Dial">
          <svg viewBox="0 0 100 100" aria-hidden="true">
            <circle cx="50" cy="50" r="43" pathLength="100" fill="none" stroke="var(--line)" strokeWidth="6"/>
            <circle cx="50" cy="50" r="43" fill="none" pathLength="100" stroke="var(--accent)"
              transform="rotate(-90 50 50)" strokeWidth="6" strokeLinecap="round" strokeDasharray={bound(data.quality,0,100)+' 100'}/>
          </svg>
          <strong>{Number(data.quality.toFixed(1))}</strong>
        </div>
        <div><h3>{t('调查质量分','Review quality')} / 100</h3>
          <p>{t('汇总图内证据、采集和查询范围。','Graph, source and scope indicators.')}</p>
        </div>
        <dl>{[[t('事件','Events'),data.events],[t('缺口','Gaps'),data.gaps],[t('冲突','Conflicts'),data.conflicts]].map(([k,v])=><div key={k}>
          <dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      </div>
      <details className="v4Disclosure">
        <summary>{t('分数组成 · 可用指标等权平均','Score breakdown · equal weight for available indicators')}</summary>
        <div className="v4Ratios">{Object.entries(data.components).map(([k,v])=>
          <span key={k}>{measures.get(k)??k}<b>{percent(v)}</b></span>)}</div>
      </details>
      <h3 className="v4Title"><Activity/>{t('各来源首次至末次观测','First to last observation by source')} · UTC</h3>
      <form className="inline v4Threshold" onSubmit={e=>{e.preventDefault();void refresh()}}>
        <label>{t('静默阈值 · 微秒','Silence threshold · µs')}
          <input type="number" data-action="quality-gap" min={1} max={Number.MAX_SAFE_INTEGER} step={1} value={threshold}
            placeholder={t('自动 · 中位数 × 5','Auto · median × 5')} onChange={e=>configure(e.target.value)}/></label>
        <button className="outline" data-action="quality-refresh" disabled={req.pending}>{t('应用','Apply')}</button>
        <div className="flex"/>
        <p className="muted">{t('静默区间','Silent intervals')} {data.silence} / {data.tested_intervals}
          {' · '}{t('节奏未知的来源','Unassessed sources')} {data.unknown_cadence}</p>
      </form>
      {threshold!==applied&&<p className="warning" role="status">{t('阈值未应用。','Threshold change pending.')}</p>}
      {data.sources.length>0&&<div className="v4Lanes">
        <div><span>{t('来源','Source')}</span><div className="v4Axis"><code>{utc(lo)}</code><code>{utc(hi)}</code></div><span>{t('事件 / 空档','Events / gaps')}</span></div>
        {data.sources.map((src,i)=><div key={i}>
          <span>{src.kind}<small>{src.source}</small></span>
          <div className="v4Lane" role="img" aria-label={utc(src.start)+' – '+utc(src.end)} title={utc(src.start)+' – '+utc(src.end)}>
            <i style={{left:pos(src.start)+'%',width:Math.max(0,pos(src.end)-pos(src.start))+'%'}}/>
          </div>
          <code>{src.events} / {src.gaps}</code>
        </div>)}
      </div>}
      {data.hypotheses.length>0&&<details className="v4Disclosure">
        <summary>{t('建议补查的记录类型（推测，未观测）','Suggested evidence to seek (hypotheses only)')} · {data.hypotheses.length}</summary>
        {data.hypotheses.map((h,i)=><div key={i}>
          {missing.get(h.check)??h.check}<ReferenceList p={p} ids={h.refs} label={label}/>
        </div>)}
      </details>}
      <div className="v4Title inline"><ListChecks/><strong>{t('待核查事项','For review')} · {findings.length}</strong><div className="flex"/>
        {types.length>0&&<select aria-label={t('按类型筛选','Filter by type')} value={type} onChange={e=>choose(e.target.value)}>
          <option value="">{t('全部类型','All types')}</option>{types.map(k=><option key={k}>{k}</option>)}
        </select>}</div>
      {findings.length?<Notes items={findings} p={p}/>:<p className="muted">{t('当前范围未发现匹配事项。未观察到的事件仍可能存在。','No matching findings. Unobserved events may still exist.')}</p>}
    </div>}
  </>
}

function HistoryPlot({steps,t}:{steps:Sensitivity['evolution'];t:Translate}){
  const [pick,select]=useState(steps.length-1)
  if(!steps.length)return null
  const ix=bound(pick,0,steps.length-1),active=steps[ix]
  const x=(i:number)=>steps.length===1?317:42+550*i/(steps.length-1)
  const y=(v:number)=>14+114*(1-bound(v))
  const points=steps.map((e,i)=>x(i)+','+y(e.posterior)).join(' ')
  return <div className="v4History">
    <div className="inline"><strong>{t('支持度演变','Evidence support over time')}</strong><div className="flex"/>
      <code>{utc(active.t)} UTC · {active.signal} · {percent(active.posterior)}</code></div>
    <svg viewBox="0 0 610 144" aria-hidden="true">
      {[0,.25,.5,.75,1].map(v=><g key={v}><text x={32} y={y(v)+4} textAnchor="end">{v*100}%</text>
        <path d={'M42 '+y(v)+'h550'} stroke="var(--outline)" strokeWidth=".6" strokeDasharray="2 3"/></g>)}
      <polygon fill="var(--accent)" opacity=".08" points={x(0)+',128 '+points+' '+x(steps.length-1)+',128'}/>
      <polyline stroke="var(--accent)" strokeWidth="2.25" fill="none" points={points}/>
      <line x1={x(ix)} x2={x(ix)} y1={14} y2={128} stroke="var(--subtle)" strokeDasharray="4 3"/>
      <circle cx={x(ix)} cy={y(active.posterior)} r={4.5} stroke="var(--canvas)" strokeWidth="2" fill="var(--accent)"/>
    </svg>
    <div className="inline">
      <code>{time(steps[0].t)}</code>
      <input type="range" aria-label={t('按时间顺序逐项查看','Inspect chronological steps')} aria-valuetext={utc(active.t)+' UTC · '+percent(active.posterior)}
        min={0} max={steps.length-1} value={ix} onChange={e=>select(Number(e.target.value))}/>
      <code>{time(steps[steps.length-1].t)}</code>
    </div>
  </div>
}

export function Causal(p:Tools){
  const {t,trace}=p,req=useAnalysis(p,'causal',true),data=req.data?.causal
  const [prior,setPrior]=useState('50'),[loss,setLoss]=useState('20'),[samples,setSamples]=useState('256')
  const [exclude,setExclude]=useState<string[]>([]),[dirty,mark]=useState(false)
  const label=labels(p)
  const submit=async()=>{
    const response=await req.run({prior:Number(prior)/100,loss:Number(loss)/100,samples:Number(samples),exclude})
    if(response)mark(false)
  }
  const toggle=(id:string)=>{
    mark(true)
    setExclude(previous=>previous.includes(id)?previous.filter(v=>v!==id):[...previous,id])
  }
  return <>
    <p className="muted">{t('在假设参数下估算依赖链支持度。模拟丢边并排除选定观测，比较原始结果。支持度不能解释为真实攻击概率。',
      'Estimate support for a dependency chain under explicit assumptions. Simulate lost edges and exclude observations. Support is not a calibrated attack probability.')}</p>
    <form onSubmit={e=>{e.preventDefault();void submit()}}>
      <fieldset className="v4Params" disabled={req.pending} onChange={()=>mark(true)}>
        <label>{t('先验 %','Prior %')}<input type="number" data-action="causal-prior" required value={prior} min={1} max={99} step={1} onChange={e=>setPrior(e.target.value)}/></label>
        <label>{t('独立丢边 %','Edge loss %')}<input type="number" data-action="causal-loss" required value={loss} min={0} max={90} step={1} onChange={e=>setLoss(e.target.value)}/></label>
        <label>{t('抽样次数','Samples')}<input type="number" required value={samples} min={64} max={1024} step={1} onChange={e=>setSamples(e.target.value)}/></label>
        <button className="primary" data-action="simulate"><Play/>{t('重新模拟','Simulate')}</button>
      </fieldset>
    </form>
    <details className="v4Disclosure">
      <summary>{t('选择要排除的观测','Exclude observations')} · {exclude.length} / 64</summary>
      <div className="ledger">
        {trace.events.map(e=><label key={e.id} className="tick"><input type="checkbox" className="v4Exclude"
          disabled={req.pending||(!exclude.includes(e.id)&&exclude.length>=64)} checked={exclude.includes(e.id)} onChange={()=>toggle(e.id)}/>
          {label(e.id)} · {time(e.t)} UTC</label>)}
      </div>
    </details>
    {dirty&&<p className="warning" role="status">{t('参数已更改，下方仍为上次结果。请重新模拟。','Settings changed. Run again to refresh these results.')}</p>}
    <Loading req={req} t={t}/>
    {data&&<div data-testid="causal">
      <Metrics values={[[t('观测支持度','Support'),percent(data.posterior)],[t('排除后','After exclusion'),percent(data.intervened)],
        [t('可达性稳定度','Reachability'),percent(data.stability)],[t('5% 至 95% 分位','P5 to P95'),data.interval.map(percent).join(' – ')]]}/>
      <HistoryPlot steps={data.evolution} t={t}/>
      <p className="v4Caption">{data.summary} · {data.samples} {t('次抽样','samples')}</p>
      <details className="v4Disclosure">
        <summary>{t('复核本次模拟参数与条件概率','Inspect assumptions and conditional probabilities')}</summary>
        <p className="muted">{t('先验','Prior')} {percent(data.prior)} · {t('状态保持','Persistence')} {percent(data.persistence)} · {t('丢边率','Loss')} {percent(data.loss)}
        {' · '}{t('排除后可达','Reachable after exclusion')} {data.retained} / {data.events}</p>
        <p className="muted">{t('下表依次为证据充分与不充分时各信号出现的假设概率。','Each pair gives the assumed signal probability for sufficient and insufficient evidence respectively.')}</p>
        <div className="v4Ratios">{Object.entries(data.emissions).map(([k,pair])=>
          <span key={k}>{k}<b>{pair.map(percent).join(' / ')}</b></span>)}</div>
      </details>
      <h3 className="v4Title"><GitBranch/>{t('逐条移除后的支持度变化','Support change after each removal')}</h3>
      {!data.influence.length&&<p className="muted">{t('没有可比较的观测。','No comparable observations.')}</p>}
      {data.influence.map(({event_id,delta})=>{
        const on=exclude.includes(event_id)
        return <div className="v4Impact" key={event_id}>
          <button onClick={()=>p.inspect(event_id)}>{label(event_id)}<ChevronRight/></button>
          <div aria-hidden="true"><i style={{left:(50+50*Math.min(0,delta))+'%',width:Math.abs(delta)*50+'%'}}/></div>
          <code>{delta>0?'+':''}{(100*delta).toFixed(2)} pp</code>
          <button className="outline" aria-pressed={on} disabled={req.pending||(!on&&exclude.length>=64)} onClick={()=>toggle(event_id)}>
            {on?<Plus/>:<Minus/>}{on?t('恢复','Restore'):t('排除','Exclude')}</button>
        </div>
      })}
    </div>}
  </>
}

function toCitations(text:string,p:Tools) {
  return text.replace(/\[#([1-9]\d{0,4})\]/g,(match,index)=>{
    const item=p.trace.events[Number(index)-1]
    return item?'['+item.id+']':match
  })
}
export function Agent(p:Tools){
  const {t,masked,trace}=p,req=useAnalysis(p,'agent'),data=req.data?.agent
  const label=labels(p)
  const [q,ask]=useState(''),[model,enable]=useState(false),[draft,write]=useState('')
  const [citation,select]=useState('1'),[stale,change]=useState(false)
  const expanded=toCitations(draft,p)
  const prompts=[
    t('检查时间顺序和缺失证据','Check timing and missing evidence'),
    t('汇总涉及的主机与进程','Summarise hosts and processes'),
    t('哪些网络事件需要复核？','Which network events need review?'),
  ]
  const run=async()=>{
    const answer=await req.run({question:q.trim(),model:!masked&&model,draft:expanded})
    if(answer)change(false)
  }
  return <>
    <p className="muted">{t('在本机按问题检索图、检查证据并复核引用。任务只读，操作记入案件审计。','Search the graph, check evidence and review citations locally. Read-only queries are audited.')}</p>
    <form onSubmit={e=>{e.preventDefault();void run()}}>
      <fieldset className="v4Inquiry" disabled={req.pending} onChange={()=>change(true)}>
        <div className="v4Suggestions">{prompts.map(s=><button type="button" key={s} onClick={()=>{ask(s);change(true)}}>{s}</button>)}</div>
        <textarea data-action="agent-query" aria-label={t('调查问题','Investigation question')} placeholder={t('请描述要核查的线索…','Describe the leads to check…')}
          rows={2} value={q} maxLength={2048} required onChange={e=>ask(e.target.value)}/>
        <details className="v4Disclosure">
          <summary>{t('交叉复核报告草稿','Review a draft report')} · {expanded.length} / 8192</summary>
          <p className="muted">{t('添加 [#序号] 引用。复核时自动对应当前图内事件。检查结果仍需人工核实。','Add [#number] references to events in this graph. Verify the review manually.')}</p>
          <textarea data-action="agent-draft" aria-label={t('报告草稿','Draft report')} value={draft} maxLength={8192} rows={4} onChange={e=>write(e.target.value)}/>
          <div className="inline">
            <select value={citation} aria-label={t('选择引用','Choose a citation')} onChange={e=>select(e.target.value)}>
              {trace.events.map((e,i)=><option value={i+1} key={i}>#{i+1} · {label(e.id)}</option>)}
            </select>
            <button type="button" data-action="agent-cite" className="outline" onClick={()=>{write(draft+' [#'+citation+']');change(true)}}>
              <Plus/>{t('添加引用','Append citation')}</button>
          </div>
          {expanded.length>8192&&<p className="warning">{t('引用展开后草稿过长，请缩短。','Expanded references exceed the draft limit.')}</p>}
        </details>
        <div className="inline">
          <label className="tick"><input type="checkbox" data-action="agent-model" disabled={masked} checked={model&&!masked} onChange={e=>enable(e.target.checked)}/>
            {t('启用本机模型','Use local models')}</label>
          <div className="flex"/>
          <button data-action="agent-run" className="primary" disabled={!q.trim()||expanded.length>8192}><ScanLine/>{t('调查并复核','Investigate')}</button>
        </div>
        <p className="muted">{masked?t('遮盖状态下已停用模型。','Models are disabled while values are masked.'):
          model?t('问题将发送到已配置的本机模型服务。请先确认服务可信并移除敏感内容。','The question goes to configured local model services. Verify them and remove sensitive details first.'):
            t('默认使用确定性检索，不调用模型服务。','Deterministic retrieval. No model service is used.')}</p>
      </fieldset>
    </form>
    <Loading req={req} t={t}/>
    {data&&<div data-testid="agent-result">
      {stale&&<p className="warning">{t('输入已更改。以下为上次调查结果。','Inputs changed. Previous results are shown.')}</p>}
      <div className="answer"><p>{data.answer}</p><ReferenceList ids={data.citations} label={label} p={p}/></div>
      {data.checks.length>0&&<div className="v4Suggestions">{data.checks.map((c,i)=><span key={i} className="badge">
        {masked?t('本机','Local'):c.model} · {c.status}</span>)}</div>}
      <h3 className="v4Title"><ListChecks/>{t('调查步骤','Investigation steps')}</h3>
      <ol className="v4Steps">{data.steps.map((s,i)=><li key={i}>
        <b>{s.name}</b><p>{s.detail}</p><ReferenceList ids={s.refs} label={label} p={p}/>
      </li>)}</ol>
      {!masked&&data.documents?.length>0&&<details className="v4Disclosure">
        <summary>{t('本地资料摘录','Local excerpts')} · {data.documents.length}</summary>
        <p className="muted">{t('摘录仅供阅读，不能直接证明事件发生。','For context only. Excerpts cannot establish events on their own.')}</p>
        {data.documents.map((doc,i)=><div className="v4Note" key={i}><b>{doc.title}</b><p>{doc.excerpt}</p></div>)}
      </details>}
      <h3 className="v4Title"><CircleHelp/>{t('复核结果','Review findings')} · {data.review.length}</h3>
      <Notes p={p} items={data.review}/>
      {!data.review.length&&<p className="muted">{t('没有返回复核意见。','No additional findings returned.')}</p>}
    </div>}
  </>
}

export function Cloud(p:Tools){
  const {t,trace,masked}=p,req=useAnalysis(p,'cloud',true),d=req.data?.cloud
  const [provider,filter]=useState('')
  const [a,start]=useState(''),[b,end]=useState(''),[dirty,mark]=useState(false)
  const [view,change]=useState<'timeline'|'inventory'|'changes'|'links'>('timeline')
  const lo=Math.min(...trace.events.map(e=>e.lo)),hi=Math.max(...trace.events.map(e=>e.hi))
  const apply=async(reset:boolean)=>{
    if(reset){start('');end('')}
    const result=await req.run(reset?{}:{compare_at:Number(a),at:Number(b)})
    if(result){mark(false);filter('');change(reset?'timeline':'changes')}
  }
  const label=labels(p)
  const timeline=d?.timeline.filter(e=>!provider||e.provider===provider)??[]
  return <>
    <p className="muted">{t('基于已导入的审计记录重建资源、身份和镜像的可见历史。没有观测的状态保持未知。','Reconstruct observed resource, identity and image histories from imported audit records. Unseen states remain unknown.')}</p>
    <form onSubmit={e=>{e.preventDefault();void apply(false)}}>
      <fieldset className="v4Params" disabled={req.pending} onChange={()=>mark(true)}>
        <label>{t('起始时点 · UTC 微秒','Earlier · UTC µs')}<input required type="number" data-action="cloud-start" value={a}
          placeholder={String(lo)} min={-Number.MAX_SAFE_INTEGER} max={b||Number.MAX_SAFE_INTEGER} onChange={e=>start(e.target.value)}/></label>
        <label>{t('结束时点 · UTC 微秒','Later · UTC µs')}<input required type="number" data-action="cloud-end" value={b}
          placeholder={String(hi)} min={a||-Number.MAX_SAFE_INTEGER} max={Number.MAX_SAFE_INTEGER} onChange={e=>end(e.target.value)}/></label>
        <button className="primary" data-action="cloud-compare"><ArrowRight/>{t('比较','Compare')}</button>
        <button className="outline" type="button" data-action="cloud-reset" onClick={()=>void apply(true)}>{t('全部','All')}</button>
      </fieldset>
      <div className="bookends">
        <button type="button" data-action="cloud-range" disabled={req.pending} className="v4Text" onClick={()=>{start(String(lo));end(String(hi));mark(true)}}>
          {t('填入当前图时间范围','Use current graph range')}</button>
        {a&&b&&<small className="muted">{utc(Number(a))} – {utc(Number(b))}</small>}
      </div>
    </form>
    <Loading req={req} t={t}/>
    {dirty&&<p className="warning" role="status">{t('时点已更改，请重新比较。','Time selection changed. Compare to refresh.')}</p>}
    {d&&<div data-testid="cloud-data">
      <Metrics values={[[t('观测','Observations'),d.events],[t('资源','Resources'),d.resources],
        [t('身份','Identities'),d.principals],[t('平台','Platforms'),d.providers.length]]}/>
      {!!(d.boundary||d.uncertain)&&<p className="warning">
        {t('跨截止点的观测','Observations spanning cutoff')} · {d.boundary} / {t('状态不确定的资源','Resources with uncertain state')} · {d.uncertain}
      </p>}
      {!d.events?<div className="labWelcome"><CloudCog/>
        <strong>{t('此范围内没有可识别的云记录','No supported cloud observations in this range')}</strong>
        <p>{t('请打开已导入云平台审计、Kubernetes 或容器事件的案件。工作台不会主动连接云平台。',
          'Open a case with cloud audit, Kubernetes or container events. The workbench does not contact cloud services.')}</p>
      </div>:<>
        <div className="scopeTools">
          {(['timeline','inventory','changes','links'] as const).map((v,i)=><button className="outline" data-action={'cloud-'+v} key={v}
            onClick={()=>change(v)} aria-pressed={view===v}>
            {[t('观测历史','History'),t('当前清单','Inventory'),t('变化','Changes'),t('关联线索','Leads')][i]} · {[d.timeline.length,d.inventory.length,d.changes.length,d.correlations.length][i]}</button>)}
          <div className="flex"/>
          {view==='timeline'&&<select value={provider} onChange={e=>filter(e.target.value)} aria-label={t('平台','Platform')}>
            <option value="">{t('全部平台','All platforms')}</option>{d.providers.map((k,i)=><option key={i}>{k}</option>)}</select>}
        </div>
        {view==='timeline'&&timeline.map((e,i)=><div className="v4Resource" key={i}>
          <code>{utc(e.t)} UTC</code><b>{e.provider}</b>
          <button onClick={()=>p.inspect(e.event_id)}>{label(e.event_id)}<ChevronRight/></button>
          <p>{[e.action,e.state,e.scope,e.resource,e.principal,e.image].filter(Boolean).join('  ·  ')}</p>
        </div>)}
        {view==='inventory'&&d.inventory.map((e,i)=><div key={i} className="v4Resource">
          <b>{e.resource}</b>
          <button onClick={()=>p.inspect(e.event_id)}>{label(e.event_id)}<ChevronRight/></button>
          <p>{e.state}</p></div>)}
        {view==='changes'&&d.changes.map((e,i)=><div key={i} className="v4Resource">
          <b>{e.resource}</b>
          <button onClick={()=>p.inspect(e.event_id)}>{label(e.event_id)}<ChevronRight/></button>
          <p>{e.before||'—'} → {e.after||'—'}</p></div>)}
        {view==='links'&&d.correlations.map((e,i)=><div className="v4Resource" key={i}>
          <b>{e.reason}</b><ReferenceList p={p} label={label} ids={e.refs}/>
        </div>)}
        {((view==='inventory'&&!d.inventory.length)||(view==='links'&&!d.correlations.length)||(view==='changes'&&!d.changes.length))&&
          <p className="muted">{t('当前比较范围没有匹配结果。','No matching results for this comparison.')}</p>}
        {masked&&<p className="muted">{t('资源代号仅在本次结果中有效。','Resource labels only apply to this result.')}</p>}
      </>}
    </div>}
  </>
}
