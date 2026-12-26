import {useEffect,useState} from 'react'
import {Archive,Check,ChevronRight,ClipboardList,FileCode2,Fingerprint,ListFilter,RefreshCw,ScanSearch,UserPlus} from 'lucide-react'
import {utc} from './model'
import {Metrics,ReferenceList,Status,Tools,labels,pinned,useRequest} from './Desk'

const sources=['auto','stix','misp','opencti','sentinel','splunk','elastic','wazuh','sigma'] as const
const sourceName={stix:'STIX',misp:'MISP',opencti:'OpenCTI',sentinel:'Sentinel',splunk:'Splunk',elastic:'Elastic',wazuh:'Wazuh',sigma:'Sigma'}
const states=['open','assigned','approved','closed'] as const
type Stage=typeof states[number]
type Source=typeof sources[number]
type Alert={
  id:string;title:string;source:Exclude<Source,'auto'>;confidence:number;techniques:string[]
  event_ids:string[];status:Stage;assignee:string;count:number;overdue?:boolean;due?:number;case_ref?:string
}
export type Queue={
  soc?:{groups:number;overdue:number;mtta_s:number|null;mttr_s:number|null;techniques:string[];open:number;unassigned:number
    acknowledged:number;resolved:number;matrix:Record<string,number>;cases:{id:string;alerts:string[]}[];handover:string[];limited:boolean}
  observed:number;indicators:number;expired:number;conflicts:number
  totals:Record<Stage,number>;alerts:Alert[];ticket?:object
}
type Task='review'|'assign'|'approve'|'close'|'ticket'
const example=JSON.stringify({
  type:'bundle',objects:[{type:'indicator',id:'indicator--bf485b60-f273-41c7-ac53-789c383dd551',
    name:'Example report',pattern_type:'stix',pattern:"[file:name = 'summary.pdf']",
    valid_from:'2025-01-01T00:00:00Z',confidence:83}],
},null,2)

export function Operations(p:Tools){
  const {t,current,masked}=p,label=labels(p)
  const req=useRequest<Queue>(),data=req.data
  const [source,format]=useState<Source>('auto'),[feed,paste]=useState('')
  const [committed,save]=useState({source,feed})
  const [filter,limit]=useState<Stage|''>(''),[selected,select]=useState('')
  const [assignee,name]=useState(''),[target,platform]=useState('jira')
  const [preview,ticket]=useState<{id:string;target:string;content:object}>()
  const [confirm,setConfirm]=useState<Task>()
  const [editing,edit]=useState(false)
  const records=data?.alerts.filter(r=>!filter||r.status===filter)??[]
  const active=records.find(r=>r.id===selected)??records[0]
  const dirty=committed.feed!==feed||committed.source!==source
  const bytes=new TextEncoder().encode(feed).length
  const viewer=current.role==='viewer',admin=!current.protected||current.role==='admin'
  const stages={open:t('待处理','Open'),assigned:t('已分配','Assigned'),approved:t('已批准','Approved'),closed:t('已关闭','Closed')}

  const run=async(action:Task='review')=>{
    if(action!=='review'&&(dirty||!active||viewer))return
    const answer=await req.run('operations',{
      ...pinned(p),masked,source,action,...(feed.trim()?{feed}:{}),
      ...(action==='review'?{}:{alert_id:active?.id}),
      ...(action==='assign'?{assignee}:{}),...(action==='ticket'?{target}:{}),
    })
    setConfirm(undefined)
    if(answer){
      save({feed,source})
      if(action==='review'){
        limit('');select(answer.alerts[0]?.id??'');edit(false)
      }else if(active){
        const next=answer.alerts.find(r=>r.id===active.id)
        if(next&&filter&&next.status!==filter)limit(next.status)
        select(active.id)
      }
      name('')
      ticket(answer.ticket&&active?{id:active.id,target,content:answer.ticket}:undefined)
    }
  }
  useEffect(()=>{void run()},[])
  const clearSelection=()=>{setConfirm(undefined);ticket(undefined);name('')}
  const stateHelp=(s:Stage)=>({
    open:t('代号仅在案件内使用。首位为英文字母，可含数字、下划线和连字符，最多 32 位。','Use a local alias of 1–32 characters. Start with a letter and use A–Z, a–z, 0–9, _ or -.'),
    assigned:current.protected?t('应由未发起分配的管理员批准。','Approval requires an administrator other than the assigning member.'):
      t('普通案件只记录本地确认，无法验证独立身份。','This local case cannot verify independent identities.'),
    approved:t('生成工单预览不会发送数据。关闭后无法再次处理同一条告警。','Ticket previews stay local. Closing this alert is final.'),
    closed:t('此项已关闭，原始观测仍可复核。','Closed. Original observations remain available.'),
  }[s])
  const reason=new Map([
    ['INVALID_FEED',t('请检查所选格式、必填字段和支持的匹配条件。','Check the format, required fields and supported conditions.')],
    ['OPERATION_LIMIT',t('超出处理上限，请缩小查询或输入范围。','Narrow the query or reduce the export size.')],
    ['UNKNOWN_ALERT',t('告警已变更，请刷新匹配项。','This alert changed. Refresh matches.')],
    ['INVALID_TRANSITION',t('处理状态已变化，请刷新匹配项。','Status changed. Refresh matches.')],
    ['INDEPENDENT_APPROVAL_REQUIRED',t('请改由另一名管理员批准。','A different administrator must approve this alert.')],
  ]).get(req.error)
  const duration=(value:number|null)=>value==null?'—':value<60?Math.round(value)+' s':Math.round(value/60)+' min'
  const handover=(data?.soc?.handover??[]).flatMap(id=>data?.alerts.filter(a=>a.id===id)??[])
  const external=active&&['wazuh','sentinel','splunk','elastic'].includes(active.source)
  return <>
    <p className="muted">{t('将当前查询与内置规则或一份离线导出对照。相同告警只计一项，来源置信度和规则等级不代表事件真实性。',
      'Correlate this query with built-in rules or one offline export. Group identical alerts. Source confidence and rule severity do not verify a finding.')}</p>
    {data?.soc&&<details className="v6Details" data-testid="soc">
      <summary>SOC · {data.soc.open} {t('未结','open')} · {data.soc.unassigned} {t('未分配','unassigned')} · {data.soc.overdue} {t('超期','overdue')}</summary>
      <Metrics values={[[t('分组','Groups'),data.soc.groups],['MTTA',duration(data.soc.mtta_s)],['MTTR',duration(data.soc.mttr_s)]]}/>
      <p>{t('样本','Samples')} · MTTA {data.soc.acknowledged} · MTTR {data.soc.resolved}</p>
      <div className="v4Suggestions">ATT&amp;CK {data.soc.techniques.map(tech=><span className="count" key={tech}>{tech} × {data.soc?.matrix[tech]}</span>)}</div>
      {data.soc.limited&&<p className="warning">{t('部分告警引用已截断，关联组可能不完整。','Some references are truncated. Related groups may be incomplete.')}</p>}
      <h3>{t('交接队列','Shift handover')} · {handover.length} / {data.soc.open}</h3>
      <div className="v6Shift">{handover.map((a,i)=><button key={a.id} data-action="handover" disabled={req.pending||dirty}
        aria-pressed={a.id===active?.id} onClick={()=>{clearSelection();select(a.id);limit('')}}>
        <b>{i+1}</b>
        <span>{masked?t('待复核项','Review item')+' · '+a.id.slice(0,8):a.title}
          <small>{t('关联组','Group')} {1+(data.soc?.cases.findIndex(g=>g.id===a.case_ref)??-1)} · {stages[a.status]} · {a.confidence} / 100</small>
        </span>
        <small className={a.overdue?'warning':'muted'}>{a.due?utc(a.due*1e6).slice(0,19)+' UTC':'—'}</small>
        <ChevronRight/>
      </button>)}</div>
    </details>}
    {!viewer&&<section className="v5Import">
      <div className="inline">
        <FileCode2 size={17}/>
        <strong>{!committed.feed.trim()?t('内置 Sigma 规则','Built-in Sigma rules'):
          committed.source==='auto'?t('已导入的记录','Imported records'):sourceName[committed.source]}</strong>
        <div className="flex"/>
        {dirty&&<span className="warning">{t('输入未应用','Unapplied input')}</span>}
        <button data-action="ops-import" className="v4Text" aria-expanded={editing} onClick={()=>{setConfirm(undefined);edit(!editing)}}>
          {editing?t('收起','Collapse'):t('更换来源','Change source')}<ChevronRight/>
        </button>
      </div>
      {editing&&<fieldset disabled={req.pending}>
        <div className="inline">
          <select value={source} data-action="ops-format" aria-label={t('来源格式','Source format')}
            onChange={e=>format(e.target.value as Source)}>
            {sources.map(key=><option key={key} value={key}>{key==='auto'?t('自动识别 JSON','Detect JSON'):sourceName[key]}</option>)}
          </select>
          {current.case_id==='Demo-01'&&<button className="outline" data-action="ops-example"
            onClick={()=>{format('stix');paste(example)}}>{t('填入 STIX 示例','Use STIX example')}</button>}
          <button className="outline" onClick={()=>{format('auto');paste('')}}>{t('清空，使用内置规则','Clear for built-in rules')}</button>
        </div>
        <textarea className="mono" data-action="ops-feed" value={feed} rows={6} maxLength={524288} autoComplete="off" spellCheck={false}
          placeholder={source==='sigma'?t('粘贴 Sigma YAML','Paste Sigma YAML'):t('粘贴离线 JSON 导出','Paste an offline JSON export')}
          aria-label={t('本地规则或情报内容','Offline rules or indicators')} onChange={e=>paste(e.target.value)}/>
        <p className="muted">{t('输入框显示原文。请仅粘贴获授权的脱敏内容。离开视图将清除输入，复查时需要同一份导出。',
          'Pasted text is visible. Use authorised, redacted exports only. Leaving this view clears the input. Reuse the same export to revisit decisions.')}</p>
        <div className="inline">
          <code className={bytes>524288?'warning':'muted'}>{(bytes/1024).toFixed(1)} / 512 KiB</code><div className="flex"/>
          <button className="outline" onClick={()=>{format(committed.source);paste(committed.feed);edit(false)}}>{t('取消','Cancel')}</button>
          <button className="primary" data-action="ops-match" disabled={bytes>524288} onClick={()=>void run()}><ScanSearch/>{t('本地匹配','Match locally')}</button>
        </div>
      </fieldset>}
    </section>}
    <div className="v4Loading" aria-live="polite">
      <Status {...req}/>{reason&&<span>{reason}</span>}
      {req.error&&<button className="outline" disabled={bytes>524288} onClick={()=>void run()}><RefreshCw/>{t('重新匹配','Refresh matches')}</button>}
    </div>
    {data&&<div data-testid="ops-result">
      <div className="inline v5Heading">
        <h3><ListFilter size={15}/>{data.observed} {t('条观测','observations')}</h3>
        <span className="muted">{data.indicators} {t('项外部输入','external entries')}</span>
        <span className={data.expired?'warning':'muted'}>{data.expired} {t('项已过期或停用','expired or disabled')}</span>
        <span className={data.conflicts?'warning':'muted'}>{data.conflicts} {t('组冲突','conflicts')}</span>
        <div className="flex"/>
        <button className="icon" aria-label={t('刷新','Refresh')} disabled={dirty||req.pending} onClick={()=>void run()}><RefreshCw/></button>
      </div>
      <div className="v5Filters">
        {(['',...states] as const).map(k=><button key={k} disabled={req.pending}
          aria-pressed={k===filter} onClick={()=>{clearSelection();limit(k);select('')}}>
          {k?stages[k]:t('全部','All')}<b>{k?data.totals[k]:data.alerts.length}</b>
        </button>)}
      </div>
      {!active?<p className="v5Summary">{t('当前筛选下没有匹配项。请核对时间窗、来源和规则支持范围。','No matching alerts. Check the window, export and supported rules.')}</p>:
        <div className="v5Panel v5Queue">
          <div className="v5Choices">{records.map(r=><button key={r.id} aria-pressed={r.id===active.id}
            disabled={req.pending} onClick={()=>{clearSelection();select(r.id)}}>
            <span>{masked?t('待复核项','Review item')+' · '+r.id.slice(0,8):r.title}
              <small>{sourceName[r.source]}　·　{r.count} {t('次命中','hits')}</small></span><ChevronRight/>
          </button>)}</div>
          <section data-testid="ops-detail">
            <div className="inline">
              <span className="badge" data-testid="ops-status">{stages[active.status]}</span>
              <span className="count">{external?t('外部告警','External alert'):active.source==='sigma'?t('规则命中','Rule match'):t('情报命中','Indicator match')}</span>
              <div className="flex"/>
              <code>{active.confidence} / 100</code>
            </div>
            {active.overdue&&<span className="warning">{t('该告警已超期','Alert overdue')}</span>}
            <h4>{masked?t('待复核项','Review item'):active.title}</h4>
            <p className="muted"><Fingerprint size={13}/>　{active.id.slice(0,12)}　·　{sourceName[active.source]} {active.assignee&&!masked&&'　·　'+active.assignee}</p>
            {!!active.techniques.length&&<div className="v4Suggestions">{active.techniques.map(v=><span className="count" key={v}>{v}</span>)}</div>}
            <h4>{t('匹配记录','Matched records')} · {active.event_ids.length}{active.count>active.event_ids.length&&t(' 条引用，最多列出 64 条',' references shown, capped at 64')}</h4>
            <ReferenceList p={p} label={label} ids={active.event_ids}/>
            <p className="v5Summary">{viewer?t('当前账户仅可查看。','Read-only member.'):stateHelp(active.status)}</p>
            {!viewer&&<fieldset disabled={dirty||req.pending}>
              {active.status==='open'&&<form className="inline" onSubmit={e=>{e.preventDefault();void run('assign')}}>
                <input value={assignee} onChange={e=>name(e.target.value)} autoComplete="off"
                  aria-label={t('分析员代号','Analyst alias')} data-action="ops-assignee" maxLength={32} placeholder="Reviewer01"/>
                <button className="primary" data-action="ops-assign" disabled={!/^[A-Za-z][A-Za-z0-9_-]{0,31}$/.test(assignee)}><UserPlus/>{t('分配','Assign')}</button>
              </form>}
              {active.status==='assigned'&&admin&&<button className="primary" data-action="ops-approve" onClick={()=>void run('approve')}><Check/>{t('批准工单预览','Approve preview')}</button>}
              {active.status==='approved'&&<>
                <div className="inline">
                  <select value={target} data-action="ops-target" aria-label={t('工单格式','Ticket type')} onChange={e=>{platform(e.target.value);ticket(undefined)}}>
                    <option value="jira">Jira</option><option value="servicenow">ServiceNow</option>
                  </select>
                  <button className="outline" data-action="ops-preview" onClick={()=>void run('ticket')}><ClipboardList/>{t('预览工单','Preview ticket')}</button>
                </div>
                {preview?.id===active.id&&preview.target===target&&<pre data-testid="ops-ticket">{JSON.stringify(preview.content,null,2)}</pre>}
                {confirm==='close'?<div className="inline v5Confirm">
                  <button className="outline" onClick={()=>setConfirm(undefined)}>{t('取消','Cancel')}</button>
                  <button className="primary" data-action="ops-confirm" onClick={()=>void run('close')}>{t('确认关闭','Confirm closure')}</button>
                </div>:<button className="v4Text" data-action="ops-close" onClick={()=>setConfirm('close')}><Archive/>{t('关闭告警','Close alert')}</button>}
              </>}
            </fieldset>}
          </section>
        </div>}
    </div>}
  </>
}
