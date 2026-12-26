import {useEffect, useState} from 'react'
import {ChevronLeft, ChevronRight, CircleCheck, Fingerprint, GitCompareArrows, Layers3, Loader2, Radar} from 'lucide-react'
import {call} from './bridge'
import {
  CaseItem, CaseRef, EventRow, Params, Trace, Translate, View, abbreviated, codeOf,
  eventTitle, opInfo, relation, time, utc,
} from './model'

type Tools = {
  refCase: CaseRef; current: CaseItem; trace: Trace; seed: EventRow; active: EventRow
  query: Params; view: View; masked: boolean; t: Translate; inspect: (id:string)=>void
}
type Tab = 'events'|'scenario'|'models'|'proof'

function labeler({trace,view,masked}:Tools) {
  const byId = new Map([...trace.events,...trace.context].map(e=>[e.id,e]))
  const labels = new Map<string,string>()
  return (id:string)=>{
    const event = byId.get(id)
    if(event){
      const row = view(event)
      return abbreviated(eventTitle(row),25)+' · '+abbreviated(row.origin_id,14)
    }
    if(!labels.has(id))labels.set(id,'Δ'+(labels.size+1))
    return masked ? labels.get(id)! : abbreviated(id,30)
  }
}

function Metrics({values}:{values:[string,number|string][]}) {
  return <div className="metrics">{values.map(([name,value])=>
    <div key={name}><strong>{value}</strong><small>{name}</small></div>)}</div>
}

export default function Studio(props:Tools) {
  const {t,refCase,trace}=props
  const [tab,choose]=useState<Tab>('events')
  const tabs=[
    ['events', Layers3, t('跨源时间线','Timeline')],
    ['scenario', GitCompareArrows, t('反事实分析','What if')],
    ['models', Radar, t('异常模型','Anomaly models')],
    ['proof', Fingerprint, t('签名与核验','Sign & verify')],
  ] as const
  return <div className="studio">
    <div className="segment tabs">{tabs.map(([id,Icon,label])=><button key={id} data-action={'studio-'+id}
      aria-pressed={tab===id} onClick={()=>choose(id)}><Icon/>{label}</button>)}</div>
    <div className="trail"><b>{refCase.case_id}</b><ChevronRight/>
      {t('快照','Snapshot')} <code>{refCase.snapshot_id.slice(0,10)}</code><ChevronRight/>
      {t('查询','Run')} <code>{trace.run_id.slice(0,10)}</code>
    </div>
    {tab==='events' && <CrossSource {...props}/>}
    {tab==='scenario' && <Scenario {...props}/>}
    {tab==='models' && <Models {...props}/>}
    {tab==='proof' && <Proof {...props}/>}
  </div>
}

type Observation = EventRow & {
  action:string;scope:string|null;resource:string|null;principal:string|null
  line_no?:number;source_id?:string;boundary:boolean
}
type Page = {
  events:Observation[];hosts:string[];next_offset:number|null
  matches:{src:string;dst:string;basis:'principal'|'resource'|'network'|'request';order:string}[]
}
function CrossSource({refCase,active,t,view,masked,inspect,query}:Tools){
  const [offset,page]=useState(0), [focus,filter]=useState(false)
  const [windowed,restrict]=useState(false)
  const [data,display]=useState<Page>(), [error,fail]=useState('')
  useEffect(()=>{
    let stale=false
    display(undefined);fail('')
    call('timeline',{...refCase,seed:focus?active.id:undefined,limit:100,offset,
      start:windowed?query.start:undefined,end:windowed?query.end:undefined})
      .then(result=>{if(!stale)display(result)})
      .catch(err=>{if(!stale)fail(codeOf(err))})
    return ()=>{stale=true}
  },[refCase,active,focus,offset,windowed,query])
  const bases={
    principal:t('同一身份','Identity'),resource:t('同一资源','Resource'),
    network:t('网络匹配','Network'),request:t('同一请求','Request')}
  const lookup=new Map(data?.events.map((e,i)=>[e.id,offset+i+1]))
  return <>
    <div className="scopeTools">
      <button className="outline" aria-pressed={!focus} onClick={()=>{filter(false);page(0)}}>{t('全部来源','All sources')}</button>
      <button className="outline" aria-pressed={focus} data-action="timeline-focus" onClick={()=>{filter(true);page(0)}}>
        {t('与选中事件匹配','Match selected')} · {abbreviated(view(active).origin_id)}</button>
      {(query.start!=null||query.end!=null)&&<button className="outline" aria-pressed={windowed} onClick={()=>{restrict(!windowed);page(0)}}>
        {t('限查询时间','Use query window')}</button>}
    </div>
    <p className="muted">{t('按 UTC 排序。同一身份、请求、资源或网络关联均为本页待核验线索，不能单独证实因果。点击记录可查看证据。',
      'Sorted by UTC. Identity, request, resource and network matches on this page are leads only. Open an event to inspect the evidence.')}</p>
    {error?<p className="warning">{error}</p>:!data?<Loader2 className="spin"/>:<>
      <div className="bookends">
        <h3>{data.events.length} {t('条记录','observations')} · {data.hosts.length} {t('台主机','hosts')} · {data.matches.length} {t('条匹配','matches')}</h3>
        <div className="miniTools">
          <button className="icon" disabled={!offset} title={t('上一页','Previous')} onClick={()=>page(offset-100)}><ChevronLeft/></button>
          <span className="mono">{offset/100+1}</span>
          <button className="icon" disabled={data.next_offset===null} title={t('下一页','Next')} onClick={()=>page(data.next_offset!)}><ChevronRight/></button>
        </div>
      </div>
      <div className="ledger" data-testid="ledger">{data.events.map((e,i)=>{
        const row=view(e), {Icon,label}=opInfo(e.op,t)
        const matches=data.matches.filter(m=>m.dst===e.id)
        return <button key={i} className="observation" aria-current={active.id===e.id} onClick={()=>inspect(e.id)}>
          <code>#{offset+i+1}</code>
          <span>{time(e.t)}<small>{utc(e.t).slice(0,10)} UTC</small></span>
          <Icon size={16}/>
          <span>{masked?label:abbreviated(e.action||label,28)}<small>{e.kind} · {row.host}</small></span>
          <span>{abbreviated(!masked&&e.principal||eventTitle(row),26)}
            <small>{!masked&&e.resource?abbreviated(e.resource,28):t('来源行','Line')+' '+(e.line_no??'—')}</small></span>
          <span>{matches.map((m,j)=><small key={j} className={m.order==='overlap'?'warning':'linked'}>
            #{lookup.get(m.src)} {m.order==='overlap'?'≈':'→'} {bases[m.basis]}</small>)}
            {e.boundary&&<small className="warning">{t('跨时间边界','Boundary')}</small>}</span>
          <ChevronRight/>
        </button>
      })}</div>
    </>}
  </>
}

type Diff = {
  before:number;after:number;added:string[];removed:string[];truncated:boolean
  new_links:[string,string,string][];lost_links:[string,string,string][]
  ranking:{event_id:string;lost:number;gained:number}[]
}
function Scenario(props:Tools) {
  const {query,seed,trace,t,inspect,view,refCase}=props, label=labeler(props)
  const [strict,toggle]=useState(query.strict), [exclude,drop]=useState<string[]>([])
  const [host,choose]=useState(0), [shift,adjust]=useState('')
  const [rank,ranked]=useState(true), [pending,wait]=useState(false)
  const [diff,display]=useState<Diff>(), [error,fail]=useState('')
  const hosts=Array.from(new Map(trace.events.map(e=>[e.host,view(e).host])))
  const run=async()=>{
    display(undefined);fail('');wait(true)
    try{
      display(await call('counterfactual',{...refCase,run_id:trace.run_id,strict,rank,exclude,
        host_offsets:Number(shift)?{[hosts[host][0]]:Number(shift)}:undefined}))
    }catch(err){fail(codeOf(err))}
    finally{wait(false)}
  }
  return <div className="duo">
    <form onSubmit={e=>{e.preventDefault();void run()}} onChange={()=>display(undefined)}>
      <h3>{t('在临时副本上重新建图','Rebuild a temporary copy')}</h3>
      <fieldset disabled={pending}>
        <details className="clock"><summary>{t('排除非起点事件','Exclude events except seed')} · {exclude.length}</summary>
          <div className="choiceList">{trace.events.filter(e=>e.id!==seed.id).map((e,i)=>
            <label key={i} className="tick"><input type="checkbox" checked={exclude.includes(e.id)}
              disabled={exclude.length>=128&&!exclude.includes(e.id)}
              onChange={ev=>drop(ev.target.checked?[...exclude,e.id]:exclude.filter(id=>id!==e.id))}/>{label(e.id)}</label>)}</div>
        </details>
        <div className="fields">
          <label>{t('校正主机','Adjust host')}<select value={host} onChange={e=>choose(Number(e.target.value))}>
            {hosts.map(([,name],i)=><option key={i} value={i}>{name}</option>)}</select></label>
          <label>{t('偏移 (μs)','Offset (μs)')}<input type="number" step="1" min="-86400000000" max="86400000000"
            placeholder="0" value={shift} onChange={e=>adjust(e.target.value)}/></label>
        </div>
        <label className="tick"><input type="checkbox" checked={strict} data-action="trial-strict" onChange={e=>toggle(e.target.checked)}/>
          {t('仅保留严格关联','Strict links only')}</label>
        <label className="tick"><input type="checkbox" checked={rank} onChange={e=>ranked(e.target.checked)}/>
          {t('逐个移除事件并计算影响','Rank individual removals')}</label>
        <button className="primary" data-action="trial">{pending?<Loader2 className="spin"/>:<GitCompareArrows/>}
          {t('对比查询结果','Compare outcomes')}</button>
      </fieldset>
      {error&&<p className="warning" role="alert">{error}</p>}
    </form>
    <div>
      <p className="muted">{t('结果只反映当前查询对条件变化的敏感程度。排名排除事件本身。原快照保持不变。',
        'This measures query sensitivity. Each score excludes the removed event itself. The original snapshot is unchanged.')}</p>
      {diff&&<div data-testid="trial">
        <Metrics values={[[t('原事件','Before'),diff.before],[t('现事件','After'),diff.after],[t('断开','Lost links'),diff.lost_links.length],[t('新增边','New links'),diff.new_links.length]]}/>
        {diff.truncated&&<p className="warning">{t('查询或排名已截断','Trace or ranking is truncated')}</p>}
        <div className="ledger">
          {[...diff.removed,...diff.added].map((id,i)=><button key={i} className="lineItem" onClick={()=>inspect(id)}>
            {diff.removed.includes(id)?'−':'+'} {label(id)}<ChevronRight/></button>)}
          {!!(diff.lost_links.length+diff.new_links.length)&&<details>
            <summary>{t('关联变化','Changed links')}</summary>
            {[...diff.lost_links,...diff.new_links].map(([a,b,k],i)=><p key={i}>
              {i<diff.lost_links.length?'−':'+'} {relation(k,t)} · {label(a)} → {label(b)}</p>)}
          </details>}
          {!!diff.ranking.length&&<h3>{t('事件敏感度 · 消失 / 新增','Sensitivity · lost / gained')}</h3>}
          {diff.ranking.map((r,i)=><button key={i} className="lineItem" onClick={()=>inspect(r.event_id)}>
            {label(r.event_id)}<span className="linked">−{r.lost} / +{r.gained}</span><ChevronRight/></button>)}
        </div>
      </div>}
    </div>
  </div>
}

type Model = {id:string;name:string;scored:number;abstained:number;threshold:number;flagged:number;ranked:{event_id:string;score:number}[]}
type Scores = {training:string;truncated:boolean;events:number;models:Model[]}
function Models(props:Tools){
  const {refCase,t,trace,inspect}=props,label=labeler(props)
  const [data,show]=useState<Scores>(), [error,fail]=useState(''), [at,choose]=useState(0), [pending,wait]=useState(false)
  const run=async()=>{
    wait(true);fail('');choose(0)
    try{show(await call('models',{...refCase,run_id:trace.run_id,algorithm:'all'}))}
    catch(err){fail(codeOf(err))}finally{wait(false)}
  }
  const model=data?.models[at]
  return <>
    <p className="muted">{t('六种本地模型使用合成样本训练。高分表示与训练样本差异较大。分数不是攻击概率，不同模型的分数不能直接相加。',
      'Six local models trained on synthetic examples. Higher scores indicate greater novelty. Scores are model-specific and do not estimate the probability of an attack.')}</p>
    {!data?<button className="primary" data-action="score" disabled={pending} onClick={run}>
      {pending?<Loader2 className="spin"/>:<Radar/>}{t('对比六种模型','Compare six models')}</button>:<>
      <div className="bookends"><h3>{data.training} · {data.events} {t('条事件','events')}</h3>
        {data.truncated&&<span className="warning">{t('已截断','Truncated')}</span>}</div>
      <div className="duo">
        <div>{data.models.map((m,i)=><button className="detection" key={m.id} data-action={'model-'+m.id} aria-pressed={i===at} onClick={()=>choose(i)}>
          <strong>{m.name}</strong><small>{m.flagged} / {m.scored} {t('高于阈值','above threshold')}</small>
        </button>)}</div>
        {model&&<div data-testid="scores">
          <Metrics values={[[t('已评分','Scored'),model.scored],[t('未评分','Abstained'),model.abstained],[t('阈值','Threshold'),model.threshold.toFixed(2)]]}/>
          <div className="ledger">{model.ranked.map(({event_id,score},i)=><button key={i} className="lineItem" onClick={()=>inspect(event_id)}>
            <span>{label(event_id)}</span><meter min={0} max={100} value={score}/>
            <code className={score>model.threshold?'warning':'linked'}>{score.toFixed(2)}</code><ChevronRight/>
          </button>)}</div>
        </div>}
      </div>
    </>}
    {error&&<p className="warning">{error}</p>}
  </>
}

type Receipt = {fingerprint:string;verified?:boolean;trusted?:boolean;files?:number;folder?:string;receipt?:string}
function Proof({t,current,trace,refCase}:Tools) {
  const [password,set]=useState(''), [repeat,again]=useState(''), [fingerprint,key]=useState('')
  const [result,receipt]=useState<Receipt>(), [pending,wait]=useState(false), [error,fail]=useState('')
  const run=async(sign:boolean)=>{
    wait(true);fail('');receipt(undefined)
    try{
      const data=sign?await call('sign',{...refCase,run_id:trace.run_id,password,brief:true})
        :await call('verify',{fingerprint:fingerprint.trim().toLowerCase()||undefined})
      if(!data.cancelled) receipt(data)
    }catch(err){fail(codeOf(err))}
    finally{set('');again('');wait(false)}
  }
  return <>
    <div className="duo">
      <form onSubmit={e=>{e.preventDefault();void run(true)}}>
        <h3>{t('签署脱敏报告','Sign redacted report')}</h3>
        <p className="muted">{t('首次使用会创建本地签名密钥。请为签名密钥设置独立密码，以后使用同一密码解锁。签名报告包含双语简报。',
          'First use creates a local signing key. Set a separate password and reuse it to unlock that key. The signed report includes a bilingual brief.')}</p>
        <label>{t('密钥密码（至少 12 个字符）','Key password (12+ characters)')}<input data-action="sign-key"
          type="password" autoComplete="new-password" maxLength={1024} value={password} onChange={e=>set(e.target.value)}/></label>
        <label>{t('确认密码','Repeat password')}<input data-action="sign-repeat" type="password" autoComplete="new-password" value={repeat} maxLength={1024} onChange={e=>again(e.target.value)}/></label>
        <button className="primary" data-action="sign" disabled={pending||current.role==='viewer'||Array.from(password).length<12||password!==repeat}>
          <Fingerprint/>{t('选择导出目录','Choose output folder')}</button>
      </form>
      <form onSubmit={e=>{e.preventDefault();void run(false)}}>
        <h3>{t('验证报告目录','Verify report folder')}</h3>
        <p className="muted">{t('请通过独立渠道确认签名者指纹。留空时仅核验文件和签名的一致性，无法确认签名者身份。',
          'Obtain the signer fingerprint independently. Leave blank to check file integrity and signature validity only.')}</p>
        <label>{t('预期公钥指纹（可选）','Expected fingerprint (optional)')}
          <input className="mono" data-action="fingerprint" placeholder="SHA-256" autoComplete="off" value={fingerprint} onChange={e=>key(e.target.value)}/></label>
        <button className="outline" data-action="verify" disabled={pending||!!fingerprint.trim()&&!/^[a-f0-9]{64}$/i.test(fingerprint.trim())}>
          <CircleCheck/>{t('选择报告目录核验','Choose signed folder')}</button>
      </form>
    </div>
    {pending&&<Loader2 className="spin"/>}
    {error&&<p className="warning" role="alert">{error}</p>}
    {result&&<div className="receipt" data-testid="proof">
      <h3>{result.verified?result.trusted?t('签名与指纹匹配','Signature and fingerprint verified'):t('签名有效，未核验身份','Valid signature, identity unverified')
        :t('已签署报告','Report signed')} · {result.folder||result.files}</h3>
      <p>{t('公钥指纹','Fingerprint')} <code>{result.fingerprint}</code></p>
      {result.receipt&&<p>{t('回执','Receipt')} <code>{result.receipt}</code></p>}
    </div>}
  </>
}
