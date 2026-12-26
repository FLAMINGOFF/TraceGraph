import {useEffect, useState, useRef} from 'react'
import {Archive,ArrowUpRight, BookOpenCheck, ChevronRight, CircleCheck, CircleHelp, Clock3, Fingerprint,
  FlaskConical, GitPullRequest, Hourglass, ListChecks, MessageCircle, Microscope, Network, PanelRightOpen,
  RefreshCw, ScanSearch, Send, ShieldCheck, UsersRound} from 'lucide-react'
import {call} from './bridge'
import {Tools,labels,Metrics,pinned,ReferenceList,Status,useRequest} from './Desk'
import {codeOf,Translate,utc} from './model'
import './v7.css'

const glossary: Record<string,[string,string]> = {
  forensics:['取证分析','Forensics'],timeline:['时间线','Timeline'],identity:['身份分析','Identity'],
  audit:['原件核查','Sources'],skeptic:['反证审查','Skeptic'],lead:['调查负责人','Coordinator'],
  check_versions:['对照文件版本与写入覆盖','Check file versions and write coverage'],
  verify_clocks:['核对时间区间和时钟校正','Check uncertainty and clock corrections'],
  confirm_principal:['核对目录主体和作用域','Confirm account and directory scope'],
  inspect_sources:['检查原始记录与采集缺口','Inspect originals and gaps'],
  test_independence:['排除只依赖进程顺序的解释','Test alternatives to process order'],
  confirm_scope:['复核调查范围与截断','Review scope and truncation'],
  reconcile:['核对其他角色标记的分歧','Resolve shared disagreement'],
  request_source:['补充独立来源后再评估','Collect another source and reassess'],
  second_review:['请求第二人复核','Request a second review'],
  unresolved:['保留未知','Inconclusive'],open:['待核查','Open'], checked:['已核查','Checked'], disputed:['有异议','Disputed'], missing:['缺少证据','Missing'],
  unknown:['无法判断','Unknown'], expected:['正常活动','Expected'], incident:['事件已确认','Incident'],
  false_positive:['误报','False positive'],outside:['超出范围','Out of scope'],covered:['范围内','In scope'],
  overlap:['重复授权','Overlapping approvals'],same:['同一主体','Same principal'],different:['不同主体','Distinct principals'],
  yes:['能确认','Established'],no:['有证据否定','Disproved'],comment:['评论','Comment'],handoff:['交接','Handoff'],ack:['签收','Acknowledge'],
  memory:['内存','Memory'], disk:['磁盘','Disk'],browser:['浏览器','Browser'],system:['系统','System'],
}
const word=(t:Translate,key:string)=>glossary[key]?t(...glossary[key]):key
const pct=(value:number|null)=>value==null?'—':(value*100).toFixed(1)+'%'
const icons=[Microscope,Clock3,Fingerprint,ShieldCheck,ScanSearch,UsersRound]
const empty=(t:Translate)=><p className="muted">{t('当前范围没有可显示的记录。','No records in this selection.')}</p>
const limited=(t:Translate)=><p className="warning">{t('仅显示部分结果，请缩小时间窗复核。','Partial results. Check a narrower window.')}</p>

type Role={role:string;task:string;state:string;concern:boolean;verified:number;refs:string[];peers:string[];revisit:string[];
  count:number;agreed:boolean;dissent:boolean;providers:{name:string;accepted:boolean;elapsed_ms:number}[]}
type CouncilData={head:string;roles:Role[];checks:{cited:number;verified:number};limited:boolean;disagreements:string[];
  plan:{role:string;step:string;rank:number}[];history:{at:number;state:string;role:string;owner?:string;reason?:string}[]}
export function Council(p:Tools) {
  const {t,masked}=p, label=labels(p)
  const req=useRequest<CouncilData>(), d=req.data
  const [role,choose]=useState('forensics'), [reason,write]=useState(''), [ref,cite]=useState('')
  const [local,allow]=useState(false)
  const run=(args={})=>req.run('v7',{...pinned(p),masked,section:'council',model:local&&!masked,...args})
  useEffect(()=>{void run()},[])
  const current=d?.roles.find(x=>x.role===role)
  const select=(id:string)=>{choose(id);write('');cite('')}
  async function respond(decision:string) {
    const result=await run({action:decision==='open'?'reset':'respond',role,reason,decision,
      ref:ref||current?.refs[0],head:d?.head})
    if(result)select(result.plan[0]?.role||role)
  }
  return <div className="seven">
    <div className="svbar">
      <p className="muted">{t('六个角色独立核查，再按共同引用复核分歧。','Six reviews, followed by a shared-citation check.')}</p>
      <div className="flex"/>
      {!masked&&<label><input type="checkbox" checked={local} onChange={e=>allow(e.target.checked)}/>
        {t('本机模型排序','Local ranking')}</label>}
      <button className="outline" disabled={req.pending} onClick={()=>run()}><RefreshCw/>{t('重新研判','Reassess')}</button>
      <Status {...req}/>
    </div>
    {d&&current&&<div data-testid="council7">
      <div className="svhero"><div><span className="svtag"><ListChecks size={15}/>{t('下一步','NEXT CHECK')}</span>
        <h2>{d.plan.length?word(t,d.plan[0].step):t('本轮复核已完成','Review complete')}</h2>
        {d.plan.length>0&&<button className="linked" onClick={()=>select(d.plan[0].role)}>{word(t,d.plan[0].role)}<ArrowUpRight/></button>}
      </div><div className="svnumbers">
        {[[d.checks.verified+'/'+d.checks.cited,t('原件核验','Verified')],[d.plan.length,t('待办','To do')],[d.disagreements.length,t('分歧','Disputed')]].map(([x,k])=>
          <div key={k}><strong>{x}</strong><small>{k}</small></div>)}
      </div></div>
      {d.limited&&limited(t)}
      <div className="svsplit">
        <div className="svrail">{d.roles.map((v,i)=>{const Icon=icons[i];return <button key={v.role} aria-pressed={v.role===role}
          onClick={()=>select(v.role)}><Icon/><span>{word(t,v.role)}<small>{v.verified}/{v.refs.length} · {word(t,v.state)}</small></span>
          <div className="flex"/>{v.state==='checked'?<CircleCheck/>:v.concern?<CircleHelp className="warning"/>:<ChevronRight/>}</button>})}</div>
        <section className="svbox"><h3><Network size={16}/>{word(t,current.role)}</h3>
          <b>{word(t,current.task)}</b>
          <p className="muted">{current.count} {t('条相关记录，已核验引文','related records · verified citations')} {current.verified}/{current.refs.length}</p>
          {current.refs.length>0?<ReferenceList p={p} label={label} ids={current.refs}/>:empty(t)}
          {current.peers.length>0&&<p>{t('共同引用','Shared with')} · {current.peers.map(k=>word(t,k)).join(' / ')}</p>}
          {current.revisit.length>0&&<p className="warning">{t('需与以下角色再核对','Reconcile with')} · {current.revisit.map(k=>word(t,k)).join(' / ')}</p>}
          {current.providers.map(v=><p key={v.name} className="muted">{v.name} · {v.elapsed_ms.toFixed()} ms · {v.accepted?t('主题一致','Topic matched'):t('未采纳','Unused')}</p>)}
          {current.dissent&&<p className="warning">{t('模型意见不一致，保留本地顺序。','Providers disagree. Keeping local order.')}</p>}
          {local&&!current.providers.length&&<p className="muted">{t('尚无本机建议，使用规则。','No local suggestion yet. Using rules.')}</p>}
          <hr/>
          <div className="svbar">{current.refs.length>0&&<select aria-label={t('引用','Reference')} value={ref||current.refs[0]} onChange={e=>cite(e.target.value)}>
            {current.refs.map(k=><option key={k} value={k}>{label(k)}</option>)}</select>}
            <div className="flex"/><button onClick={()=>respond('open')} disabled={req.pending||current.state==='open'}>{t('重新打开','Reopen')}</button></div>
          <textarea data-action="sv-reason" placeholder={t('输入复核理由。意见仅改变计划，不改写原始记录。','Review rationale. Only the plan changes.')}
            value={reason} onChange={e=>write(e.target.value)} maxLength={500}/>
          <div className="svbar">{['checked','disputed','missing','unresolved'].map(k=><button key={k} data-action={'sv-'+k} className={k==='checked'?'primary':'outline'}
            disabled={req.pending||!reason.trim()||(!current.refs.length&&['checked','disputed'].includes(k))} onClick={()=>respond(k)}>{word(t,k)}</button>)}</div>
        </section>
      </div>
      <h4>{t('核查队列','Review queue')}</h4>
      {d.plan.map((s,i)=><button className="svrow" key={s.role} onClick={()=>select(s.role)}><code>0{i+1}</code>{word(t,s.step)}<div className="flex"/>{word(t,s.role)}<ChevronRight/></button>)}
      {!!d.history.length&&<details><summary>{t('复核记录','Activity')} · {d.history.length}</summary>
        {d.history.map(r=><p key={r.at}>{utc(r.at)} · {word(t,r.role)} · {word(t,r.state)} {r.owner} {r.reason}</p>)}</details>}
    </div>}
  </div>
}

type Entry={run:string;snapshot:string;outcome:string;score:number;order:number|null;actions:number|null;structure:number|null;
  partial:boolean;note?:string;next_step?:string;same:boolean;at:number;source:string}
export function Memory7(p:Tools){
  const {t,masked}=p
  const [note,write]=useState(''), [step,next]=useState(''), [outcome,set]=useState('unknown')
  const [selected,select]=useState<string[]>([]), [matches,show]=useState<Entry[]>([]), [busy,wait]=useState(false)
  const [error,fail]=useState(''), [partial,limit]=useState(false)
  const pool=p.cases.filter(c=>c.case_id!==p.refCase.case_id&&!c.locked&&c.role!=='viewer')
  const search=async(save=false)=>{
    wait(true); fail('');const all:Entry[]=[];let capped=false
    try{
      for(const source of [p.refCase.case_id,...selected]){
        const same=source===p.refCase.case_id
        const data=await call('v7',{...pinned(p),masked,section:'memory',...(same?save?{action:'save',note,next_step:step,outcome}:
          {action:'list'}:{action:'match',other_case_id:source})})
        all.push(...data.matches.map((r:Entry)=>({...r,source})))
        capped ||= data.limited||data.query_partial
        if(same&&save){write('');next('')}
      }
    }catch(e){fail(codeOf(e))}
    finally{show(all.sort((a,b)=>b.score-a.score));limit(capped);wait(false)}
  }
  useEffect(()=>{void search()},[])
  return <div className="seven"><p className="muted">{t('保存人工复盘，再检索获准的案例。评分由结构、顺序和操作频次组成，仅供比较。','Archive a review. Compare structure, order and action counts across selected cases.')}</p>
    <div className="svbox">
      <div className="svbar"><Archive size={16}/><b>{t('收录当前调查','Archive this run')}</b>
        <select value={outcome} onChange={e=>set(e.target.value)}>{['unknown','expected','incident','false_positive'].map(k=>
          <option value={k} key={k}>{word(t,k)}</option>)}</select></div>
      <textarea placeholder={t('人工结论与误报原因','Conclusion and false positive rationale')} maxLength={1200} value={note} onChange={e=>write(e.target.value)}/>
      <div className="svbar"><input data-action="memory-step" className="flex" placeholder={t('有效的补证方式','Useful follow-up')} value={step} onChange={e=>next(e.target.value)} maxLength={600}/>
        <button data-action="memory-save" className="primary" disabled={busy||!note.trim()||!step.trim()} onClick={()=>search(true)}>{t('收录','Archive')}</button></div>
    </div>
    <div className="svbar">{pool.map(c=><label key={c.case_id}><input type="checkbox" disabled={busy} checked={selected.includes(c.case_id)}
      onChange={e=>select(e.target.checked?[...selected,c.case_id]:selected.filter(k=>k!==c.case_id))}/>{c.case_id}</label>)}
      <div className="flex"/><Status error={error} pending={busy}/><button className="outline" onClick={()=>search()} disabled={busy}><ScanSearch/>{t('检索对照','Compare')}</button></div>
    {partial&&limited(t)}
    {!matches.length&&!busy&&empty(t)}
    {matches.map(r=><section className="svbox" key={r.source+r.at} data-testid="match7">
      <div className="svbar"><b>{r.source}</b><code>{r.run.slice(0,10)}</code><span className="badge">{word(t,r.outcome)}</span>
        <div className="flex"/><strong className="linked">{r.same?t('本次记录','Current'):pct(r.score)}</strong></div>
      {(['structure','order','actions'] as const).map((k,i)=><div className="svscore" key={k}><span>{[t('结构','Structure'),t('顺序','Order'),t('操作','Actions')][i]}</span>
        <meter min="0" max="1" value={r[k]??0}/><code>{pct(r[k])}</code></div>)}
      {r.partial&&limited(t)}{masked?<p className="muted">{t('复盘文字已遮盖','Notes masked')}</p>:<><p>{r.note}</p><p className="linked">{r.next_step}</p></>}
    </section>)}
  </div>
}

type Correlation={events:number;namesakes:number;links:number;limited:boolean;conflicts:string[];families:Record<string,number>;
  identities:{basis:string;hosts:number;scopes:number;names:number;refs:string[]}[];counts:Record<string,number>;
  changes:{ref:string;state:string;tickets:string[]}[];artifacts:{refs:string[];families:string[];gap_us:number;basis:string}[]}
export function Correlate(p:Tools){
  const {t}=p,label=labels(p),req=useRequest<Correlation>(),d=req.data
  const [input,set]=useState(''), [invalid,error]=useState(false),[radius,seconds]=useState(60)
  const run=()=>{
    try{
      req.clear()
      const a=JSON.parse(input||'{}')
      if(!a||Array.isArray(a)||typeof a!=='object'||Object.keys(a).some(k=>!['aliases','changes'].includes(k)))throw Error()
      error(false)
      void req.run('v7',{...pinned(p),section:'correlate',masked:p.masked,radius_us:radius*1000000,
        aliases:a.aliases,changes:a.changes})
    }catch{error(true)}
  }
  useEffect(run,[])
  return <div className="seven">
    <p className="muted">{t('查看快照时间窗内的跨来源观测。目录映射和审批仅用于对照，不合并主体，不关闭告警。','Window-wide comparison. Directory mappings and approvals never merge identities or close alerts.')}</p>
    <div className="svbox">
      <div className="svbar"><GitPullRequest size={17}/><b>{t('目录映射与变更单','Directory and change records')}</b>
        <div className="flex"/><label>{t('邻近范围 · 秒','Proximity · s')}<input type="number" min="0" max="3600" value={radius} onChange={e=>{req.clear();seconds(Number(e.target.value))}}/></label></div>
      <textarea spellCheck={false} rows={3} value={input} maxLength={260000} onChange={e=>{req.clear();set(e.target.value)}}
        placeholder={'{"aliases":[{"scope":"org","principal":"p1","subject":"id1","start":0,"end":60}],"changes":[]}'}/>
      <div className="svbar"><small>{t('时段使用 UTC 微秒，左闭右开。','Use half-open UTC microsecond intervals.')}</small><div className="flex"/>
        <Status pending={req.pending} error={invalid?'INVALID_JSON':req.error}/>
        <button className="primary" onClick={run} disabled={req.pending}>{t('核对','Check')}</button></div>
    </div>
    {d&&<div data-testid="correlate7">
      <Metrics values={[[t('观测','Events'),d.events],[t('同名跨域','Namesakes'),d.namesakes],[t('冲突','Conflicts'),d.conflicts.length],[t('取证线索','Leads'),d.links]]}/>
      {d.limited&&limited(t)}
      <h4>{t('身份与变更范围','Identities and changes')}</h4>
      {!!d.conflicts.length&&<ReferenceList p={p} label={label} ids={d.conflicts}/>}
      {!d.identities.length&&empty(t)}
      {d.identities.map((x,i)=><div className="svbox" key={i}>
        <b>{x.basis==='directory'?t('目录映射','Directory mapping'):t('源域账户','Scoped account')}</b> · {x.hosts} {t('主机','hosts')} · {x.scopes} {t('域','scopes')} · {x.names} {t('标识','IDs')}
        <ReferenceList {...{p,label}} ids={x.refs}/></div>)}
      <div className="svbar">{Object.entries(d.counts).map(([k,n])=><span className="badge" key={k}>{word(t,k)} · {n}</span>)}</div>
      {d.changes.map(c=><button className="svrow" key={c.ref} onClick={()=>p.inspect(c.ref)}>{label(c.ref)}<div className="flex"/>{word(t,c.state)} {c.tickets.join(' / ')}<ChevronRight/></button>)}
      <h4>{t('取证结果关联','Forensic correlation')}</h4>
      <div className="svbar">{Object.entries(d.families).map(([k,n])=><span className="badge" key={k}>{word(t,k)} · {n}</span>)}</div>
      {d.artifacts.map((x,i)=><div className="svbox" key={i}>
        {x.families.map(k=>word(t,k)).join(' + ')} · {x.gap_us} μs · {x.basis==='nearby'?t('仅时间邻近','Time only'):t('共享资源标识','Same resource ID')}
        <ReferenceList {...{p,label}} ids={x.refs}/></div>)}
    </div>}
  </div>
}

type Message={id:string;kind:string;at:number;reply:string;ref:string;user:string;assignee:string;text:string}
type BoardData={head:string;items:Message[];authenticated:boolean}
export function Board(p:Tools){
  const {t,masked}=p,label=labels(p)
  const req=useRequest<BoardData>(),d=req.data
  const [text,write]=useState(''),[assignee,assign]=useState(''),[kind,set]=useState('comment')
  const [ref,cite]=useState(p.trace.events.find(e=>e.id===p.active.id)?.id||p.seed.id),[reply,to]=useState('')
  const [auto,sync]=useState(false), [changed,mark]=useState(false)
  const [draftHead,anchor]=useState<string|undefined>()
  const load=async()=>{
    const data=await req.run('board',{...pinned(p),masked})
    if(data&&draftHead!==undefined&&data.head!==draftHead)mark(true)
  }
  const live=useRef({load,pending:req.pending})
  live.current={load,pending:req.pending}
  useEffect(()=>{void load()},[])
  useEffect(()=>{
    if(!auto)return
    const id=setInterval(()=>{if(!live.current.pending&&document.visibilityState==='visible')void live.current.load()},8000)
    return ()=>clearInterval(id)
  },[auto])
  const post=async()=>{
    const data=await req.run('post',{...pinned(p),masked,head:draftHead??d?.head,text,assignee:kind==='handoff'?assignee:'',event_id:ref,reply,kind})
    if(data){write('');assign('');to('');set('comment');anchor(undefined);mark(false)}
  }
  const select=(m:Message,accept=false)=>{
    cite(m.ref);to(m.id);set(accept?'ack':'comment');anchor(d?.head)
    if(accept)write(t('已收到，开始复核。','Received for review.'))
  }
  return <div className="seven">
    <div className="svbar">
      <p className="muted">{t('评论和交接绑定此快照、查询与原始引用。','Posts are tied to this snapshot, run and citation.')}</p>
      <div className="flex"/>
      <label><input type="checkbox" checked={auto} onChange={e=>sync(e.target.checked)}/>{t('每 8 秒同步','Sync every 8 s')}</label>
      <button className="outline" disabled={req.pending} onClick={load}><RefreshCw/>{t('刷新','Refresh')}</button>
      <Status {...req}/>
    </div>
    {d&&<div data-testid="board7">
      {!d.authenticated&&<p className="warning">{t('普通案件使用本地身份。跨成员交接请使用受保护案件。','Local identity. Use a protected case for handoffs.')}</p>}
      {masked&&<p className="muted">{t('遮盖状态下隐藏作者、接收人与正文。','Participants and notes are masked.')}</p>}
      {p.current.role!=='viewer'&&<section className="svbox">
        <div className="svbar">
          <select aria-label={t('类型','Type')} value={kind} onChange={e=>{set(e.target.value);to('')}}>
            <option value="comment">{word(t,'comment')}</option>
            {d.authenticated&&<option value="handoff">{word(t,'handoff')}</option>}
            {kind==='ack'&&<option value="ack">{word(t,'ack')}</option>}
          </select>
          <select className="flex" aria-label={t('证据','Evidence')} disabled={kind==='ack'} value={ref} onChange={e=>{cite(e.target.value);to('')}}>
            {p.trace.events.map(e=><option key={e.id} value={e.id}>{label(e.id)}</option>)}
          </select>
          {kind==='handoff'&&<input placeholder={t('成员账号','Recipient')} value={assignee} maxLength={64} onChange={e=>assign(e.target.value)}/>}
        </div>
        {reply&&<button onClick={()=>{to('');set('comment')}}>{t('回复','Reply')} #{reply.slice(0,8)} ×</button>}
        <textarea data-action="board-text" maxLength={1600} value={text} placeholder={t('添加核查意见或下一步任务','Add a review note or next step')}
          onChange={e=>{write(e.target.value);if(draftHead===undefined)anchor(d.head)}}/>
        <div className="svbar">
          {changed&&<button className="warning" onClick={()=>{anchor(d.head);mark(false)}}>{t('已收到新消息，阅读后点击更新草稿版本','Posts changed. Review and rebase this draft.')}</button>}
          <div className="flex"/><button data-action="board-send" className="primary" disabled={changed||req.pending||!text.trim()||kind==='handoff'&&!assignee.trim()} onClick={post}><Send/>{t('提交','Post')}</button>
        </div>
      </section>}
      {!d.items.length&&empty(t)}
      {d.items.map(m=><article className="svbox" key={m.id} data-testid="board-item">
        <div className="svbar"><MessageCircle size={16}/><b>{word(t,m.kind)}</b><code>#{m.id.slice(0,8)}</code>
          {m.reply&&<span>↳ #{m.reply.slice(0,8)}</span>}{m.user} {m.assignee&&'→ '+m.assignee}<div className="flex"/><small>{utc(m.at)} UTC</small></div>
        <p>{m.text}</p>
        <div className="svbar"><button className="linked" onClick={()=>p.inspect(m.ref)}>{label(m.ref)}<ArrowUpRight/></button><div className="flex"/>
          {p.current.role!=='viewer'&&<button className="outline" onClick={()=>select(m)}>{t('回复','Reply')}</button>}
          {m.kind==='handoff'&&p.current.user===m.assignee&&!d.items.some(n=>n.kind==='ack'&&n.reply===m.id)&&
            <button className="primary" onClick={()=>select(m,true)}>{word(t,'ack')}</button>}</div>
      </article>)}
    </div>}
  </div>
}

type Session={session:string;step:number;remaining:number;level:number;question:[string,string];choices:string[];
  events:{number:number;text:string;extra:boolean}[];extra:boolean;finished:boolean;expired?:boolean;answer:string;
  chosen:number[];missed:number[];extra_refs:number[];debrief:[string,string];elapsed:number;precision:number;recall:number;score:number;incorrect:boolean}
export function Training(p:Tools) {
  const {t}=p,req=useRequest<Session>(),d=req.data
  const [level,choose]=useState(1),[refs,pick]=useState<number[]>([]),[choice,vote]=useState('')
  const [tick,time]=useState(0)
  const run=async(action:string)=>{
    const next=await req.run('v7',{...pinned(p),section:'training',action,level,session:d?.session,choice,refs})
    if(next){time(0);if(action==='start'){pick([]);vote('')}}
  }
  const live=useRef({run,pending:req.pending})
  live.current={run,pending:req.pending}
  useEffect(()=>{
    if(!d||d.finished)return
    const start=Date.now()
    const interval=setInterval(()=>{
      const age=Math.floor((Date.now()-start)/1000)
      time(age)
      if(!live.current.pending&&(age>=d.remaining||(age>=10&&d.step<2)))void live.current.run('status')
    },1000)
    return ()=>clearInterval(interval)
  },[d])
  const levels=[t('初级','Intro'),t('中级','Intermediate'),t('高级','Advanced'),t('专家','Expert')]
  const seconds=Math.max(0,(d?.remaining??0)-tick)
  return <div className="seven">
    <p className="muted">{t('合成演练独立于当前案件。每 30 秒推进一轮，也可提前推进。离开视图会结束本次练习。','Synthetic exercise only. Waves arrive every 30 seconds or on demand. Leaving ends this exercise.')}</p>
    <div className="svbar"><Status {...req}/></div>
    {(!d||d.finished)&&<div className="svbar">
      {levels.map((x,i)=><button key={x} className={'svlevel '+(i===level-1?'picked':'')} aria-pressed={i===level-1}
        onClick={()=>choose(i+1)}><span>0{i+1}</span>{x}<small>{[10,7,5,3][i]} min</small></button>)}
      <button className="primary" data-action="training-start" onClick={()=>run('start')} disabled={req.pending}><FlaskConical/>{t('开始演练','Start exercise')}</button>
    </div>}
    {d&&<div data-testid="training7">
      <div className="svhero"><div><span className="svtag"><BookOpenCheck size={15}/>{levels[d.level-1]} · {d.finished?t('复盘','Debrief'):(d.step+1)+' / 3'}</span>
        <h2>{t(...d.question)}</h2></div><div className="svnumbers">
        {d.finished?<strong>{d.score}/100</strong>:<><Hourglass size={18}/><strong>{Math.floor(seconds/60)}:{String(seconds%60).padStart(2,'0')}</strong></>}
      </div></div>
      {d.finished&&<div className="svbox" data-testid="debrief7"><h3>{d.expired?t('超时','Expired'):d.incorrect?t('判断有误','Incorrect'):t('判断正确','Correct')} · {word(t,d.answer)}</h3>
        <p>{t(...d.debrief)}</p>
        <Metrics values={[[t('引用准确率','Precision'),pct(d.precision)],[t('证据召回','Recall'),pct(d.recall)],[t('遗漏编号','Missed'),d.missed.join(', ')||'—'],[t('用时','Time'),d.elapsed+'s']]}/>
      </div>}
      <h4>{t('选择支持判断的证据','Select supporting evidence')}</h4>
      {d.events.map(e=><label className="svrow" key={e.number}>
        <input type="checkbox" disabled={req.pending||d.finished} checked={(d.finished?d.chosen:refs).includes(e.number)} onChange={a=>pick(a.target.checked?[...refs,e.number]:refs.filter(i=>i!==e.number))}/>
        <code>#{e.number}</code><span>{e.text}</span><div className="flex"/>
        {e.extra&&<small>{t('补证','Extra')}</small>}
        {d.finished&&(d.missed.includes(e.number)?<span className="warning">{t('遗漏','Missed')}</span>:d.extra_refs.includes(e.number)?
          <span className="warning">{t('无关','Unrelated')}</span>:d.chosen.includes(e.number)?<CircleCheck size={15}/>:null)}
      </label>)}
      {!d.finished&&<>
        <div className="svbar"><button className="outline" data-action="training-more" disabled={req.pending||d.extra} onClick={()=>run('request')}>
          <PanelRightOpen/>{d.extra?t('已申请补证','Requested'):t('申请补证','Request evidence')}</button>
          <button className="outline" data-action="training-next" disabled={req.pending||d.step>=2} onClick={()=>run('next')}>{t('下一轮','Next wave')}<ChevronRight/></button></div>
        <div className="svbox svbar">{d.choices.map(k=><label key={k}><input type="radio" disabled={req.pending} name="training" value={k} checked={choice===k} onChange={()=>vote(k)}/>{word(t,k)}</label>)}
          <div className="flex"/><button className="primary" data-action="training-submit" disabled={req.pending||!choice} onClick={()=>run('submit')}>{t('提交判断','Submit')}</button></div>
      </>}
    </div>}
  </div>
}
