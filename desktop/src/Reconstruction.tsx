import {useEffect, useState} from 'react'
import {ArrowRight, Check, ChevronLeft, ChevronRight, CircleAlert, CircleCheck, CircleHelp, ClipboardCheck, Files, GitCompareArrows, Pause, Play, Plus, RotateCcw, ScanLine, UsersRound} from 'lucide-react'
import {ReferenceList,Status,Tools,labels,pinned,useRequest} from './Desk'
import {time,utc} from './model'

type Plan = {
  summary:string;limited:boolean;needs:number;optimal:boolean;selected:string[];joint_gain?:number;witness?:string[]
  checks:{id:string;name:string;detail:string;gain:number;conditions:number[];sensitivity:number[];covers:string[];refs:string[];start:number;end:number}[]
  hypotheses:{name:string;weight:number}[]
}
export type Playback = {
  summary:string;limited:boolean;at:number;compare_at:number;frames:{t:number;events:number;hosts:number}[]
  tracks:{id:string;kind:string;label:string;host:string;before:string;after:string;uncertain:boolean;changes:{t:number;status:string;event_id:string}[]}[]
}
type Board = {
  retrieval?:{hits:{ref:string;rank:number;verified:boolean;direct:boolean}[]
    limited:boolean;segments:{checkpoint:string;start:number;end:number;refs:string[];size:number}[];providers:{name:string;elapsed_ms:number;output_tokens:number|null;accepted:boolean}[]}
  summary:string;limited:boolean;agents:{role:string;name:string;detail:string;refs:string[];status:'ok'|'review'|'unknown'}[]
  report:string;audit:string;verified:number;review:{code:string;detail:string;refs:string[]}[];checks:{model:string;status:string;topic?:string|null}[]
}
type Sections = {plan:Plan;machine:Playback;panel:Board}
function useSection<K extends keyof Sections>(p:Tools,section:K){
  const request=useRequest<Pick<Sections,K>&{digest:string;limited:boolean}>()
  const run=(options:Record<string,unknown>={})=>request.run('insight',{
    ...pinned(p),masked:p.masked,language:p.t('zh','en'),section,...options,
  })
  const result=request.data?.[section]
  const status=<div className="v4Loading" aria-live="polite">
    <Status {...request}/>
    {request.pending&&<span>{p.t('正在复核本机记录…','Reviewing local observations…')}</span>}
    {(request.data?.limited||result?.limited)&&<span className="warning"><CircleAlert size={15}/>{p.t('只覆盖部分记录，缩小查询范围后再核查。','Partial result. Narrow the query for a closer review.')}</span>}
  </div>
  return {run,result,status,pending:request.pending,error:request.error}
}
const safeTime=(x:string)=>/^-?\d+$/.test(x)&&Number.isSafeInteger(Number(x))

// Joint information differs from the sum of overlapping checks. Match the
// three-state conditional model using the rounded weights available in the UI.
function joint(plan:Plan,selection:string[]){
  const checks=plan.checks.filter(v=>selection.includes(v.id))
  if(checks.length>10||checks.some(c=>c.conditions.length!==plan.hypotheses.length))return null
  const probabilities=plan.hypotheses.map(h=>h.weight)
  const entropy=(weights:number[])=>-weights.reduce((sum,v)=>v>0?sum+v*Math.log2(v):sum,0)
  function residual(level:number,weights:number[]):number{
    if(level===checks.length)return entropy(weights)
    const chance=checks[level].conditions
    let sum=0
    for(const outcome of [false,true]){
      const next=weights.map((v,i)=>v*(outcome?chance[i]:1-chance[i]))
      const total=next.reduce((a,b)=>a+b,0)
      if(total>0)sum+=total*residual(level+1,next.map(x=>x/total))
    }
    return sum
  }
  return Math.max(0,entropy(probabilities)-residual(0,probabilities))
}

export function EvidencePlan(p:Tools){
  const {t}=p,label=labels(p)
  const {run,result:data,pending,status}=useSection(p,'plan')
  const [prior,change]=useState(50),[applied,commit]=useState(50)
  const [picked,select]=useState<string[]>([]),[expanded,expand]=useState('')
  const review=async()=>{
    const answer=await run({prior:prior/100})
    if(answer){commit(prior);select(answer.plan.selected);expand(answer.plan.selected[0]||answer.plan.checks[0]?.id||'')}
  }
  useEffect(()=>{void review()},[])
  const coverage=new Set(data?.checks.filter(c=>picked.includes(c.id)).flatMap(c=>c.covers))
  const estimate=data&&joint(data,picked)
  const suggested=data?.selected.length===picked.length&&data.selected.every(v=>picked.includes(v))
  const highest=Math.max(0.001,...(data?.checks.map(c=>c.gain)??[]))
  return <>
    <p className="muted">{t('比较候选解释，按预期信息增益安排核查顺序。调整计划只改变当前视图，不会补写证据。',
      'Compare hypotheses and prioritise evidence by expected information gain. Editing the selection leaves the original observations unchanged.')}</p>
    <div className="v5Band inline">
      <label>{t('先验','Prior')}<input type="range" min={1} max={99} value={prior} data-action="plan-prior" disabled={pending}
        onChange={e=>change(Number(e.target.value))}/><code>{prior}%</code></label>
      {prior!==applied&&<span className="warning">{t('先验待应用','Prior changed')}</span>}
      <div className="flex"/>
      <button className="outline" data-action="plan-run" disabled={pending} onClick={review}><RotateCcw/>{t('重新估计','Recompute')}</button>
    </div>
    {status}
    {data&&<div data-testid="plan">
      <div className="v5Plan">
        <div>
          <h3>{t('候选解释的相对权重','Relative hypothesis weights')}</h3>
          {data.hypotheses.map(({name,weight},i)=><div className="v5Hypothesis" key={i}>
            <span><i/>{name}</span>
            <div className="v5Rail"><div style={{width:100*Math.max(0,Math.min(1,weight))+'%'}}/></div>
            <code>{(weight*100).toFixed(1)}%</code>
          </div>)}
          {!data.hypotheses.length&&<p className="muted">{t('证据不足以区分解释。','Insufficient evidence to distinguish hypotheses.')}</p>}
        </div>
        <div>
          <h3>{data.optimal?t('最小核查集合','Minimum evidence set'):t('建议核查集合','Suggested evidence set')}</h3>
          <div className="v5Large">{data.selected.length} <small>/ {data.checks.length} {t('项核查','checks')}</small></div>
          {data.joint_gain!=null&&<p className="muted">{t('建议集合的联合增益','Expected joint gain')}　<code>{data.joint_gain.toFixed(3)} bit</code></p>}
        </div>
      </div>
      <p className="v5Summary">{data.summary}</p>
      {!!data.witness?.length&&<details className="v4Disclosure">
        <summary>{t('起点到最远端的最短路径，按查询方向','Shortest route to the farthest endpoint in query order')} · {data.witness.length}</summary>
        <ReferenceList p={p} ids={data.witness} label={label}/>
      </details>}
      <div className="inline v5Heading"><h3><Files size={16}/>{t('核查项','Evidence checks')}</h3>
        <span className="badge" data-testid="plan-picked" aria-live="polite">{picked.length} {t('项已选','selected')}</span>
        <span className="muted">{t('需求覆盖','Needs covered')}　{coverage.size} / {data.needs}</span>
        <div className="flex"/>
        {estimate!=null&&<span className="muted">{t('所选集合增益','Selected gain')}　<code data-testid="selected-gain">≈ {estimate.toFixed(3)} bit</code></span>}
        <button className="v4Text" data-action="plan-reset" disabled={suggested} onClick={()=>select(data.selected)}>
          <RotateCcw/>{t('恢复建议','Use suggested set')}</button>
      </div>
      {!data.checks.length&&<p className="muted">{t('当前范围无核查建议。','No additional checks suggested for this query.')}</p>}
      {data.checks.map(item=>{
        const active=expanded===item.id, checked=picked.includes(item.id)
        return <section className={'v5Check'+(active?' active':'')} key={item.id}>
          <div>
            <button className="v5Tick" role="checkbox" aria-checked={checked} aria-label={item.name} data-action="plan-check"
              onClick={()=>select(checked?picked.filter(v=>v!==item.id):[...picked,item.id])}>{checked&&<Check/>}</button>
            <button className="v5CheckName" aria-expanded={active} onClick={()=>expand(active?'':item.id)}>
              <span>{item.name} {data.selected.includes(item.id)&&<small>{t('建议','Suggested')}</small>}</span>
              <div className="v5Rail"><div style={{width:Math.max(0,100*item.gain/highest)+'%'}}/></div>
              <code>{item.gain.toFixed(3)} bit</code><ChevronRight/>
            </button>
          </div>
          {active&&<div className="v5Detail"><p>{item.detail}</p>
            <p className="muted">UTC　{utc(item.start)}　–　{utc(item.end)}　·　{item.covers.length} {t('项需求','needs')}</p>
            <p className="muted">{t('增益敏感性区间','Gain sensitivity range')}　<code>{item.sensitivity.map(v=>v.toFixed(3)).join(' – ')} bit</code></p>
            <ReferenceList ids={item.refs} label={label} p={p}/>
          </div>}
        </section>
      })}
    </div>}
  </>
}

// Keep the full frame list when a comparison returns a shorter prefix.
// Scrubbing uses only the aggregate counts; one explicit request compares states.
export function TimeMachine(p:Tools){
  const {t}=p,label=labels(p)
  const {run,result:data,pending,status,error}=useSection(p,'machine')
  const [frames,replace]=useState<Playback['frames']>([])
  const [start,setStart]=useState(''),[end,setEnd]=useState('')
  const [playing,play]=useState(false),[active,show]=useState('')
  const [kind,filter]=useState(''),[diff,onlyDiff]=useState(false)
  const [limit,take]=useState(25)
  const refresh=async(reset=false)=>{
    play(false)
    const response=await run(reset?{}:{compare_at:Number(start),at:Number(end)})
    if(!response)return
    const view=response.machine
    if(reset)replace(view.frames)
    setStart(String(view.compare_at));setEnd(String(view.at))
    show('');filter('');onlyDiff(false);take(25)
  }
  useEffect(()=>{void refresh(true)},[])
  const index=frames.reduce((j,f,i)=>f.t<=Number(end)?i:j,-1)
  const frame=frames[index],peak=Math.max(1,...frames.map(f=>f.events))
  const dirty=data&&(!safeTime(start)||!safeTime(end)||Number(start)!==data.compare_at||Number(end)!==data.at)
  const allowed=safeTime(start)&&safeTime(end)&&Number(start)<=Number(end)
  const seek=(ix:number)=>{
    const next=frames[ix]
    if(!next)return
    setEnd(String(next.t))
    if(Number(start)>next.t)setStart(String(next.t))
  }
  useEffect(()=>{
    if(!playing)return
    if(index>=frames.length-1){play(false);return}
    const timer=window.setTimeout(()=>seek(index+1),580)
    return ()=>window.clearTimeout(timer)
  },[playing,index,frames])
  const kindLabel=(key:string)=>new Map([
    ['process',t('进程','Process')],['file',t('文件','File')],['registry',t('注册表','Registry')],
    ['disk',t('磁盘','Disk')],['vm',t('虚拟机','VM')],['memory',t('内存','Memory')],
    ['network',t('网络','Network')],['permission',t('权限','Permission')],['session',t('会话','Session')],
  ]).get(key)??key
  const kinds=Array.from(new Set(data?.tracks.map(row=>row.kind)))
  const rows=data?.tracks.filter(row=>(!kind||row.kind===kind)&&(!diff||row.before!==row.after||row.uncertain))??[]
  return <>
    <p className="muted">{t('按帧预览累计观测数。设定两个时点后比较历史状态，重叠的时间区间保留不确定性。',
      'Preview cumulative observations by frame. Compare two instants to reconstruct recorded states. Overlapping time intervals retain uncertainty.')}</p>
    {status}
    {error&&!data&&<button className="outline" onClick={()=>void refresh(true)}>{t('重试','Retry')}</button>}
    {data&&<div data-testid="machine-view">
      {!!frames.length&&<div className="v5Playback">
        <div className="inline">
          <button className="icon" data-action="machine-prev" aria-label={t('上一帧','Previous frame')} disabled={pending||index<=0}
            onClick={()=>{play(false);seek(index-1)}}><ChevronLeft/></button>
          <button className="v5Play" data-action="machine-play" aria-label={playing?t('暂停','Pause'):t('播放','Play')}
            disabled={pending||frames.length<2} onClick={()=>{if(index>=frames.length-1)seek(0);play(!playing)}}>
            {playing?<Pause/>:<Play/>}</button>
          <button className="icon" data-action="machine-next" aria-label={t('下一帧','Next frame')} disabled={pending||index>=frames.length-1}
            onClick={()=>{play(false);seek(index+1)}}><ChevronRight/></button>
          <code>{Math.max(0,index+1)} / {frames.length}</code>
          <div className="flex"/>
          {frame&&<><span className="badge">{frame.events} {t('条观测','observations')}</span>
            <span className="badge">{frame.hosts} {t('台主机','hosts')}</span>
            <code>{utc(frame.t)} UTC</code></>}
        </div>
        <div className="v5FrameBars" aria-hidden="true">{frames.map((f,i)=>
          <span key={i} style={{height:Math.max(1,100*f.events/peak)+'%'}} data-stage={i===index?'cursor':i>index?'next':f.t<Number(start)?'old':'past'}/>
        )}</div>
        <input type="range" min={0} max={frames.length-1} disabled={pending||frames.length===1} data-action="machine-slider"
          aria-label={t('预览帧','Preview frame')} value={Math.max(0,index)} onChange={e=>{play(false);seek(Number(e.target.value))}}/>
        <div className="inline v5Ticks"><code>{time(frames[0].t)}</code><div className="flex"/>
          <span>{t('等距帧 · 仅预览','Evenly spaced frames · Preview')}</span><div className="flex"/><code>{time(frames.at(-1)!.t)}</code></div>
      </div>}
      <form className="timePair inline" onSubmit={e=>{e.preventDefault();if(allowed)void refresh()}}>
        <label>{t('基准时点','Baseline')} · UTC µs<input data-action="machine-from" value={start} disabled={pending||playing} className="mono"
          inputMode="numeric" onChange={e=>setStart(e.target.value)}/></label>
        <ArrowRight/>
        <label>{t('比较时点','Comparison')} · UTC µs<input data-action="machine-to" value={end} disabled={pending||playing} className="mono"
          inputMode="numeric" onChange={e=>setEnd(e.target.value)}/></label>
        <button className="outline" type="button" data-action="machine-reset" disabled={pending} onClick={()=>void refresh(true)}>
          <RotateCcw/>{t('全时段','Full window')}</button>
        <button className="primary" data-action="machine-compare" disabled={!allowed||pending||playing}><GitCompareArrows/>{t('比较状态','Compare')}</button>
      </form>
      {!allowed?<p className="warning" role="alert">{t('请输入有效的 UTC 微秒整数，基准时点不得晚于比较时点。','Enter valid UTC microseconds, with the baseline first.')}</p>:
        dirty?<p className="warning" role="status">{t('时点已调整，以下仍是上次比较结果。','Time selection changed. The comparison below is from the previous run.')}</p>:null}
      <div className="inline v5Heading">
        <h3>{t('对象变化','Object history')} · {rows.length}</h3>
        <select aria-label={t('对象类型','Object type')} value={kind} onChange={e=>{filter(e.target.value);take(25)}}>
          <option value="">{t('全部类型','All types')}</option>
          {kinds.map(k=><option key={k} value={k}>{kindLabel(k)}</option>)}
        </select>
        <label className="tick"><input data-action="machine-changed" type="checkbox" checked={diff} onChange={e=>onlyDiff(e.target.checked)}/>
          {t('仅变化或不确定','Changed or uncertain')}</label>
      </div>
      <p className="v5Summary">{data.summary}</p>
      <div className="v5TrackHeader"><span>{t('对象与主机','Object and host')}</span><span>{utc(data.compare_at)}</span><span>{utc(data.at)}</span></div>
      {rows.slice(0,limit).map(row=><section className="v5Record" key={row.id}>
        <button className="v5Track" aria-expanded={active===row.id} onClick={()=>show(row.id===active?'':row.id)}>
          <span>{row.label}<small>{kindLabel(row.kind)} · {row.host}</small></span>
          <span>{row.before}</span>
          <span className={row.uncertain?'warning':row.before!==row.after?'linked':''}>
            {row.uncertain&&<CircleHelp size={15} aria-label={t('不确定','Uncertain')}/>}{row.after}</span>
          <ChevronRight/>
        </button>
        {active===row.id&&<div className="v5Changes">
          {row.changes.map((change,i)=><button key={i} onClick={()=>p.inspect(change.event_id)}>
            <code>{utc(change.t)}</code><span>{change.status}</span><span>{label(change.event_id)}</span><ChevronRight/></button>)}
          {!row.changes.length&&<p className="muted">{t('这段时间没有直接观测。','No direct observations during this interval.')}</p>}
        </div>}
      </section>)}
      {!rows.length&&<p className="muted">{t('当前筛选范围没有记录。','No records match this view.')}</p>}
      {rows.length>limit&&<button className="outline" onClick={()=>take(limit+25)}>{t('显示更多','Show more')}</button>}
    </div>}
  </>
}

export function ReviewPanel(p:Tools){
  const {t,masked}=p,label=labels(p),{run,result:data,status,pending}=useSection(p,'panel')
  const [question,ask]=useState(''),[draft,write]=useState(''),[model,enable]=useState(false)
  const [focus,choose]=useState(''),[stale,mark]=useState(false),[citation,select]=useState('1')
  const rows=[...p.trace.events,...p.trace.context]
  const expanded=draft.replace(/\[#([1-9]\d{0,4})\]/g,(tok,n)=>{
    const row=rows[Number(n)-1]
    return row?'['+row.id+']':tok
  })
  const start=async()=>{
    const response=await run({...(question.trim()?{question:question.trim()}:{}),draft:expanded,model:model&&!masked})
    if(!response)return
    const roles=response.panel.agents
    choose((roles.find(v=>v.status==='review')??roles[0])?.role||'')
    mark(false)
  }
  const selected=data?.agents.find(v=>v.role===focus)
  const cite=(fragment:string,i:number)=>{
    const position=fragment.match(/^\[#([1-9]\d{0,4})\]$/)
    if(!position)return fragment
    const event=rows[Number(position[1])-1]
    return event?<button className="v5InlineRef" key={i} onClick={()=>p.inspect(event.id)}
      title={label(event.id)}>{fragment}</button>:fragment
  }
  const states={ok:t('已核查','Checked'),review:t('待复核','Review'),unknown:t('依据不足','Unknown')}
  return <>
    <p className="muted">{t('不同角色独立检查已保存的查询，汇总相互矛盾的解释和待核查事项。可点开每个角色追溯引用。',
      'Review the saved query from multiple perspectives and compare conflicting explanations. Select a role for its evidence.')}</p>
    <form onSubmit={e=>{e.preventDefault();void start()}}>
      <fieldset className="v4Inquiry" disabled={pending} onChange={()=>mark(true)}>
        <div className="inline v5Question">
          <input maxLength={2048} data-action="panel-question" aria-label={t('复核重点','Review focus')} value={question}
            placeholder={t('可选，输入复核重点或留空检查当前查询','Enter a review focus or leave blank for the saved query')} onChange={e=>ask(e.target.value)}/>
          <button className="primary" data-action="panel-start" disabled={expanded.length>8192}><UsersRound/>{t('联合复核','Run joint review')}</button>
        </div>
        <details className="v4Disclosure">
          <summary>{t('附加报告草稿与引用','Attach a draft and references')} · {expanded.length} / 8192</summary>
          <p className="muted">{t('使用 [#1] 引用当前图中的记录。复核重点若限定了范围，范围外的引用将提示未知。',
            'Use [#1] to cite the current graph. Citations outside the review focus are reported as unknown.')}</p>
          <textarea rows={3} maxLength={8192} data-action="panel-draft" aria-label={t('待检查草稿','Draft to check')} value={draft}
            onChange={e=>write(e.target.value)}/>
          <div className="inline">
            <select value={citation} aria-label={t('引用记录','Event to cite')} onChange={e=>select(e.target.value)}>
              {rows.map((r,i)=><option value={i+1} key={r.id}>#{i+1} · {label(r.id)}</option>)}
            </select>
            <button type="button" className="outline" data-action="panel-cite" onClick={()=>{write(draft+' [#'+citation+']');mark(true)}}>
              <Plus/>{t('添加引用','Append citation')}</button>
          </div>
          {expanded.length>8192&&<p className="warning">{t('展开引用后超过字数限制。','Draft too long after expanding references.')}</p>}
        </details>
        <div className="inline v5Model">
          <label className="tick"><input data-action="panel-model" type="checkbox" disabled={masked} checked={!masked&&model} onChange={e=>enable(e.target.checked)}/>
            {t('启用本机模型','Use local models')}</label>
          <p className={model&&!masked?'warning':'muted'}>{masked?t('遮盖状态下已停用模型。','Models are disabled in masked mode.'):
            model?t('仅向已配置的本机模型服务发送主题类别和汇总计数。','Only the topic category and aggregate counts go to configured local models.'):
            t('只运行本地规则与检索，不调用模型服务。','Local checks and retrieval only. No model calls.')}</p>
        </div>
      </fieldset>
    </form>
    {status}
    {data&&<div data-testid="panel-result">
      {stale&&<p className="warning" role="status">{t('输入已改动，下方保留上次结果。','Inputs changed. Previous results are shown.')}</p>}
      <div className="v5Overview"><ClipboardCheck/><p>{data.summary}</p><span className="badge">{t('原件已核','Verified')} {data.verified}</span></div>
      {data.retrieval&&<details className="v6Details" data-testid="retrieval">
        <summary>{t('本地检索','Local retrieval')} · {data.retrieval.hits.length} {t('项','hits')} · {data.retrieval.providers.length} {t('个模型','providers')}</summary>
        <p>{t('权重表示查询相关度。点击记录可核对引文。','Weights rank relevance. Open a record to check a citation.')}</p>
        {data.retrieval.limited&&<span className="warning">{t('检索范围受限','Partial retrieval')}</span>}
        <div className="v6Shift">{data.retrieval.hits.map(hit=><button key={hit.ref} onClick={()=>p.inspect(hit.ref)}>
          <b>{hit.rank.toFixed(3)}</b><span>{label(hit.ref)}
            <small>{hit.direct?t('直接匹配','Direct match'):t('图上邻居','Graph neighbor')}</small>
          </span>
          <small>{hit.verified?t('原件已核','Verified'):t('待核','Review')}</small><ChevronRight/>
        </button>)}</div>
        {data.retrieval.segments.map((segment,i)=><details key={i}>
          <summary>{t('时间段','Segment')} {i+1} · {segment.size} {t('条','records')} · {utc(segment.start)} → {utc(segment.end)}</summary>
          <ReferenceList ids={segment.refs} {...{p,label}}/>
        </details>)}
        {data.retrieval.providers.map((provider,i)=><p key={i}>{masked?'#'+(i+1):provider.name} · {Math.round(provider.elapsed_ms)} ms · {provider.output_tokens??'—'} tokens · {provider.accepted?t('通过','Accepted'):t('未采用','Skipped')}</p>)}
      </details>}
      <div className="v5Panel">
        <div className="v5Choices">
          {data.agents.map(agent=>{
            const Icon=agent.status==='ok'?CircleCheck:agent.status==='review'?CircleAlert:CircleHelp
            return <button data-action={'review-'+agent.role} data-status={agent.status} key={agent.role}
              onClick={()=>choose(agent.role)} aria-pressed={agent.role===focus}>
              <Icon/><span>{agent.name}</span><ChevronRight/>
            </button>
          })}
        </div>
        <section>
          {selected&&<>
            <div className="inline"><h3>{selected.name}</h3><div className="flex"/>
              <span data-status={selected.status} className="badge">{states[selected.status]}</span></div>
            <p className="v5Body">{selected.detail}</p>
            {selected.role==='critic'&&data.review.map((item,i)=><div className="v5Critic" key={i}>
              <p><code>{item.code}</code>　{item.detail}</p>
              <ReferenceList p={p} ids={item.refs} label={label}/>
            </div>)}
            <h4>{t('关联记录','Referenced events')} · {selected.refs.length}</h4>
            <ReferenceList ids={selected.refs} label={label} p={p}/>
          </>}
        </section>
      </div>
      <details className="v4Disclosure" open>
        <summary>{t('综合报告草稿','Combined draft')}</summary>
        <p className="v5Body">{data.report.split(/(\[#\d+\])/g).map(cite)}</p>
        {!!data.checks.length&&<div className="v4Suggestions">{data.checks.map((c,i)=><span className="count" key={i}>{[c.model,c.topic,c.status].filter(Boolean).join(' · ')}</span>)}</div>}
        <p className="muted">{t('审计摘要','Audit digest')}　<code>{data.audit}</code></p>
      </details>
    </div>}
  </>
}
