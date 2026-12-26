import {useEffect, useState} from 'react'
import {ChevronLeft, ChevronRight, CircleCheck, Fingerprint, GitCompareArrows, Layers3, Loader2, Radar} from 'lucide-react'
import {call} from './bridge'
import {
  CaseItem, CaseRef, EventRow, Params, Trace, Translate, View, abbreviated, codeOf,
  eventTitle, opInfo, relation, time, utc,
} from './model'

import {BookOpen, Clock3, FileCheck2, FlaskConical, GitFork, History, Link2, MessagesSquare, Network, ShieldHalf, Tags} from 'lucide-react'
import {Metrics,Tools,labels as labeler} from './Desk'
import {StateView,EntityView,Theories} from './Investigate'
import {Center,Replay,Privacy,Cluster} from './Provenance'
import {Journal,Consult} from './Journal'
import {Lab,Review} from './Research'
import {Approvals,useApproval} from './Approvals'
import {ClipboardCheck,Activity,BrainCircuit,CloudCog,NotebookPen} from 'lucide-react'
import {Quality,Causal,Cloud,Agent} from './Insight'
import {Search,Route,UsersRound,TimerReset,ChartNoAxesCombined,ListFilter,X} from 'lucide-react'
import {EvidencePlan,TimeMachine,ReviewPanel} from './Reconstruction'
import {Adaptive} from './Adaptive'
import {Reliability} from './Reliability'
import {Operations} from './Operations'

import {Council,Correlate,Memory7,Board,Training} from './Workspace7'
import {Lab7} from './Lab7'
import {GraduationCap,Library,MessagesSquare as Discussion,Workflow} from 'lucide-react'

export default function Studio(props:Tools) {
  const {t,refCase,trace}=props
  const groups=[
    {caption:t('调查与演练 · 7.0','Investigation · 7.0'), tools:[
      ['council',UsersRound,t('调查会议','Review council'),Council],
      ['fusion',Workflow,t('身份与取证','Forensic links'),Correlate],
      ['memory',Library,t('案件记忆库','Case memory'),Memory7],
      ['board',Discussion,t('评论与交接','Case board'),Board],
      ['engineering',FlaskConical,t('规则与研究','Rule engineering'),Lab7],
      ['training',GraduationCap,t('调查演练','Training'),Training],
    ]},
    {caption:t('综合研判','Analysis & triage'), tools:[
      ['reliability',ShieldHalf,t('证据可靠性','Reliability'),Reliability],
      ['plan',Route,t('补证计划','Evidence plan'),EvidencePlan],
      ['machine',TimerReset,t('状态回放','State playback'),TimeMachine],
      ['adaptive',ChartNoAxesCombined,t('行为基线','Behaviour'),Adaptive],
      ['panel',UsersRound,t('联合复核','Joint review'),ReviewPanel],
      ['operations',ListFilter,t('情报与告警','Alert queue'),Operations],
    ]},
    {caption:t('调查','Investigate'), tools:[
      ['events', Layers3, t('跨源时间线','Timeline'),CrossSource],
      ['quality',Activity,t('证据完整度','Coverage'),Quality],
      ['state', Clock3, t('历史状态','Time travel'),StateView],
      ['entities',Network,t('身份与资产','Entities'),EntityView],
      ['theories',GitFork,t('竞争假设','Hypotheses'),Theories],
      ['causal',BrainCircuit,t('因果敏感性','Sensitivity'),Causal],
      ['scenario', GitCompareArrows, t('反事实沙箱','Sandbox'),Scenario],
      ['cloud',CloudCog,t('云资源历史','Cloud history'),Cloud],
      ['cluster',Link2,t('跨案聚类','Case clusters'),Cluster],
    ]},
    {caption:t('分析与研究','Research'),tools:[
      ['consult',MessagesSquare,t('知识问答','Consult'),Consult],
      ['agent',NotebookPen,t('调查与复核','Inquiry & review'),Agent],
      ['journal',BookOpen,t('工作流笔记','Notebook'),Journal],
      ['models', Radar, t('异常模型','Anomaly models'),Models],
      ['lab',FlaskConical,t('研究实验室','Experiments'),Lab],
      ['review',Tags,t('独立标注','Label review'),Review],
    ]},
    {caption:t('证据管理','Evidence'),tools:[
      ['center', FileCheck2,t('证据中心','Evidence center'),Center],
      ['audit',History,t('调查回放','Replay'),Replay],
      ['privacy',ShieldHalf,t('隐私检查','Privacy'),Privacy],
      ['approvals',ClipboardCheck,t('任务与审批','Approvals'),Approvals],
      ['proof', Fingerprint, t('签名与核验','Sign & verify'),Proof],
    ]},
  ] as const
  const tabs=[...groups[0].tools,...groups[1].tools,...groups[2].tools,...groups[3].tools,...groups[4].tools]
  type Tab=typeof tabs[number][0]
  const [tab,choose]=useState<Tab>('events')
  const [visited,remember]=useState<Tab[]>(['events'])
  const [search,filter]=useState('')
  const matches=(id:string,title:string)=>(id+' '+title).toLowerCase().includes(search.trim().toLowerCase())
  const active=tabs.find(([id])=>id===tab)!
  return <div className="studio">
    <div className="deskMenu" role="navigation" aria-label={t('工作台视图','Views')}
      onKeyDown={e=>{
        const options=Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('button[data-action]'))
        const at=options.indexOf(e.target as HTMLButtonElement)
        if(at<0){
          if(e.target instanceof HTMLInputElement && options[0]){
            if(e.key==='ArrowDown'){e.preventDefault();options[0].focus()}
            if(e.key==='Enter'){e.preventDefault();options[0].click();options[0].focus()}
          }
          return
        }
        if(e.key==='ArrowRight'){
          e.preventDefault()
          document.querySelector<HTMLElement>('.deskPane:not([hidden])')?.focus()
          return
        }
        const i=e.key==='Home'?0:e.key==='End'?options.length-1:e.key==='ArrowDown'?at+1:e.key==='ArrowUp'?at-1:null
        if(i===null)return
        e.preventDefault()
        options[(i+options.length)%options.length].focus()
      }}>
      <section className="v5Search">
        <Search size={14}/>
        <input data-testid="studio-search" type="text" spellCheck={false} autoComplete="off" value={search} maxLength={50}
          placeholder={t('查找视图','Find a view')} aria-label={t('查找视图','Find a view')} onChange={e=>filter(e.target.value)}/>
        {search&&<button type="button" aria-label={t('清除查找','Clear search')} onClick={()=>filter('')}><X size={14}/></button>}
      </section>
      {!tabs.some(([id,,title])=>matches(id,title))&&<p className="muted">{t('无匹配视图','No matching views')}</p>}
      {groups.map(g=>g.tools.some(([id,,title])=>matches(id,title))&&<div key={g.caption}><h3>{g.caption}</h3>
        {g.tools.map(([id,Icon,label])=>matches(id,label)&&<button key={id} data-action={'studio-'+id}
          aria-pressed={tab===id} onClick={()=>{if(!visited.includes(id))remember([...visited,id]);choose(id)}}>
          <Icon/>{label}</button>)}
      </div>)}
    </div>
    <div className="deskMain">
      <div className="trail"><b>{refCase.case_id}</b><ChevronRight/>
        {t('快照','Snapshot')} <code>{refCase.snapshot_id.slice(0,10)}</code><ChevronRight/>
        {t('查询','Run')} <code>{trace.run_id.slice(0,10)}</code>
        <div className="flex"/><span className="badge">{props.masked?t('已遮盖','Masked'):t('本地显示','Local view')}</span>
      </div>
      {tabs.map(([id,,,Panel])=>visited.includes(id)&&(!['board','training','approvals' ,'proof','machine','operations','reliability'].includes(id)||tab===id)&&<div className="deskPane" key={id} hidden={id!==tab} role="region" aria-label={active[2]} tabIndex={-1}>
        <h2 aria-live="polite">{active[2]}</h2>
        {props.current.role==='viewer'&&['council','fusion','memory','engineering','training'].includes(id)?
          <p className="muted">{t('此操作需要分析员或管理员权限。','This action requires an analyst or administrator.')}</p>:
          <Panel {...props}/>}
      </div>)}
    </div>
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
  const [changes,patch]=useState<Record<string,{dt:string,op:string}>>({})
  const edits = Object.entries(changes).flatMap(([id,item])=>{
    const source=trace.events.find(e=>e.id===id)
    if(!source||exclude.includes(id)||(!item.op&&!Number(item.dt)))return []
    return [{event_id:id,t:Number(item.dt)?source.t+Number(item.dt):undefined,op:item.op||undefined}]
  })
  const [diff,display]=useState<Diff>(), [error,fail]=useState('')
  const hosts=Array.from(new Map(trace.events.map(e=>[e.host,view(e).host])))
  const run=async()=>{
    display(undefined);fail('');wait(true)
    try{
      display(await call('counterfactual',{...refCase,run_id:trace.run_id,strict,rank,exclude,edits,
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
        <details className="clock"><summary>{t('修改临时副本','Edit sandbox')} · {edits.length} / 32</summary>
          <p className="muted">{t('时间偏移为整数微秒。已移除的记录跳过编辑。','Offset in whole microseconds. Excluded events skip edits.')}</p>
          <div className="choiceList">{trace.events.filter(e=>!exclude.includes(e.id)).map((e,i)=>{
            const item=changes[e.id]??{dt:'',op:''}
            const update=(props:Partial<typeof item>)=>patch({...changes,[e.id]:{...item,...props}})
            return <div className="editBox" key={i}>
              <span>{label(e.id)}</span>
              <div className="inline"><input type="number" step="1" data-action="offset-event" aria-label={t('事件偏移','Event shift')}
                placeholder="Δ μs" min={-86400000000} max={86400000000} value={item.dt} onChange={x=>update({dt:x.target.value})}/>
              {['read','partial','replace'].includes(e.op)&&<select value={item.op} aria-label={t('动作','Operation')} onChange={x=>update({op:x.target.value})}>
                <option value="">{opInfo(e.op,t).label}</option>
                {['read','partial','replace'].filter(op=>op!==e.op).map(op=><option key={op} value={op}>{opInfo(op,t).label}</option>)}</select>}
              </div></div>
          })}</div>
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
        <button className="primary" data-action="trial" disabled={edits.length>32}>{pending?<Loader2 className="spin"/>:<GitCompareArrows/>}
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

type Model = {reasons?:{unknown:number;isolated:number;other:number};id:string;name:string;scored:number;abstained:number;threshold:number;flagged:number;ranked:{event_id:string;score:number;explanation?:string;delta?:number}[]}
type Scores = {transition?:{scored:number;abstained:number;ranked:{event_id:string;history:number;matched:number;score:number}[]};activity?:{scored:number;abstained:number;ranked:{event_id:string;peers:number;same:number;score:number}[]};training:string;truncated:boolean;events:number;models:Model[]}
function Models(props:Tools){
  const {refCase,t,trace,inspect}=props,label=labeler(props)
  const [data,show]=useState<Scores>(), [error,fail]=useState(''), [at,choose]=useState(0), [pending,wait]=useState(false)
  const run=async(algorithm:'all'|'extended')=>{
    wait(true);fail('');choose(0)
    try{show(await call('models',{...refCase,run_id:trace.run_id,algorithm}))}
    catch(err){fail(codeOf(err))}finally{wait(false)}
  }
  const model=data?.models[at]
  return <>
    <p className="muted">{t('本地模型使用合成样本训练。高分表示与训练样本差异较大。分数不是攻击概率，不同模型的分数不能直接相加。',
      'Local models trained on synthetic examples. Higher scores indicate greater novelty. Scores are model-specific and do not estimate the probability of an attack.')}</p>
    <div className="v4ModelBar inline">
      <button className="outline" data-action="score" aria-pressed={data?.models.length===6} disabled={pending} onClick={()=>void run('all')}>
        <Radar/>{t('基础模型 · 6','Baseline · 6')}</button>
      <button className="outline" data-action="score-extended" aria-pressed={data?.models.length===7} disabled={pending} onClick={()=>void run('extended')}>
        <BrainCircuit/>{t('扩展模型 · 7','Extended · 7')}</button>
      {pending&&<Loader2 className="spin" role="status"/>}
    </div>
    {data&&<>
      <div className="bookends"><h3>{data.training} · {data.events} {t('条事件','events')}</h3>
        {data.truncated&&<span className="warning">{t('已截断','Truncated')}</span>}</div>
      {data.transition&&<details className="v4Disclosure">
        <summary data-action="transition-context">{t('历史动作转移图','Prior action transitions')} · {data.transition.scored} / {data.events}</summary>
        <p className="muted">{t('先用同一主体更早的记录打分，再学习这一组动作。显示匹配权重、此前转移次数和新颖度。时间重叠的动作归为一组。无告警阈值。',
          'Each group is scored before learning from it. Matching weight, prior transitions and novelty are shown. Overlapping times form one group. No alert threshold.')}</p>
        {data.transition.ranked.map(r=><button className="lineItem" key={r.event_id} onClick={()=>inspect(r.event_id)}>
          <span>{label(r.event_id)}</span><code>{r.matched} / {r.history}　{r.score.toFixed(2)}</code><ChevronRight/>
        </button>)}
        {!data.transition.scored&&<p className="muted">{t('至少需要同一前序状态的两次历史转移。','At least two earlier transitions from the same state are required.')}</p>}
      </details>}
      {data.activity&&<details className="v4Disclosure">
        <summary data-action="peer-context">{t('同主体活动稀有度','Peer rarity')} · {data.activity.scored} / {data.events}</summary>
        <p className="muted">{t('单独统计同范围、主机和主体在五分钟内的邻近活动。每项显示同类次数、对照数和稀有度，未与图模型评分合并。',
          'Activity within five minutes for the same scope, host and actor. Counts of matching peers, total peers and rarity are separate from graph scores.')}</p>
        {data.activity.ranked.map(r=><button className="lineItem" key={r.event_id} onClick={()=>inspect(r.event_id)}>
          <span>{label(r.event_id)}</span><code>{r.same} / {r.peers}　{r.score.toFixed(2)}</code><ChevronRight/>
        </button>)}
        {!data.activity.scored&&<p className="muted">{t('同主体对照不足。','Insufficient comparable observations.')}</p>}
      </details>}
      <div className="duo">
        <div>{data.models.map((m,i)=><button className="detection" key={m.id} data-action={'model-'+m.id} aria-pressed={i===at} onClick={()=>choose(i)}>
          <strong>{m.name}</strong><small>{m.flagged} / {m.scored} {t('高于阈值','above threshold')}</small>
        </button>)}</div>
        {model&&<div data-testid="scores">
          <Metrics values={[[t('已评分','Scored'),model.scored],[t('未评分','Abstained'),model.abstained],[t('阈值','Threshold'),model.threshold.toFixed(2)]]}/>
          {model.reasons&&<p data-testid="abstentions" className="muted">
            {t('未评分原因','Abstentions')} · {t('未知','Unknown')} {model.reasons.unknown}
            {' · '}{t('孤立节点','Isolated')} {model.reasons.isolated}{' · '}{t('其他','Other')} {model.reasons.other}
          </p>}
          <div className="ledger"><p className="muted">{t('Δ 展示替换此节点动作后的得分差，反映模型敏感度。','Δ shows the score difference after substituting this action. It measures model sensitivity.')}</p>{model.ranked.map(({event_id,score,explanation,delta},i)=><button key={i} className="lineItem" onClick={()=>inspect(event_id)}>
            <span>{label(event_id)}{explanation&&<small>{explanation}</small>}</span><meter min={0} max={100} value={score}/>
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
  const approval=useApproval(t,current,trace.run_id,refCase.snapshot_id,'sign')
  const [password,set]=useState(''), [repeat,again]=useState(''), [fingerprint,key]=useState('')
  const [result,receipt]=useState<Receipt>(), [pending,wait]=useState(false), [error,fail]=useState('')
  const run=async(sign:boolean)=>{
    wait(true);fail('');receipt(undefined)
    try{
      const data=sign?await call('sign',{...refCase,task:approval.task,run_id:trace.run_id,password,brief:true})
        :await call('verify',{fingerprint:fingerprint.trim().toLowerCase()||undefined})
      if(!data.cancelled){receipt(data);if(sign&&approval.task)void approval.refresh?.()}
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
        {approval.field}
        <button className="primary" data-action="sign" disabled={approval.blocked||pending||current.role==='viewer'||Array.from(password).length<12||password!==repeat}>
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
