import {useEffect, useState} from 'react'
import {ArrowRight, ChevronRight, CirclePlus, GitCompareArrows, Globe, Minus, RefreshCw, Search, X} from 'lucide-react'
import {Tools,pinned,labels,Metrics,useRequest,Status,Citation,ReferenceList} from './Desk'
import {Translate, abbreviated, utc} from './model'

type Moment = {
  at:number;compare_at:number; first:number;last:number;truncated:boolean;observed:number;uncertain:number
  states:{type:string;key:string;host:string;status:string;event_id:string;t:number;uncertain:boolean}[]
  diff:{added:string[];removed:string[];changed:string[];new_links:string[][];lost_links:string[][]
    details:{type:string;key:string;before:string|null;after:string|null;change:string}[]}
  heatmap:{start:number;end:number;count:number;gaps:number;uncertain:number;hosts:number}[]
}

function typeName(k:string,t:Translate){
  const names: Record<string,string>={
    process:t('进程','Process'),session:t('会话','Session'),file:t('文件','File'),network:t('网络','Network'),
    permission:t('权限','Permission'),host:t('主机','Host'),account:t('账户','Account'),
    principal:t('身份','Principal'),actor:t('主体','Actor'),resource:t('资源','Resource'),
    asset:t('资产','Asset'),identity:t('身份','Identity'),object:t('对象','Object'),
    added:t('新增','Added'),removed:t('移除','Removed'),changed:t('变化','Changed'),
  }
  const states:Record<string,string>={observed:'已观察',created:'已创建',terminated:'记录终止',replaced:'已覆盖',
    partial:'局部写入',deleted:'记录删除',read_only:'仅读取',path_observed:'观察到路径',sign_in:'登录',
    failed:'失败',sign_out:'登出',unknown:'未知',change_request:'变更请求',sent:'发送',received:'接收'}
  return names[k]??t(states[k]??k,k.replaceAll('_',' '))
}
const stamp=(us:number)=>utc(us).replace(' ','T')
const fromUtc=(v:string)=>{
  const m=v.match(/^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?$/)
  return m?Date.parse(m[1]+'Z')*1000+Number((m[2]||'').padEnd(6,'0')):NaN
}

export function StateView(p:Tools){
  const {refCase,t,masked,inspect}=p,label=labels(p)
  const request=useRequest<Moment>(),d=request.data
  const [a,setA]=useState(''), [b,setB]=useState(''), [view,select]=useState('records')
  const [kind,filter]=useState(''), [shade,paint]=useState<'count'|'gaps'|'uncertain'|'hosts'>('count')
  const [base,remember]=useState<Moment>()
  const refresh=async(at?:number,compare_at?:number)=>{
    const row=await request.run('history',{...refCase,at,compare_at})
    if(row){
      if(at==null)remember(row)
      setA(stamp(row.compare_at));setB(stamp(row.at));filter('')
    }
  }
  useEffect(()=>{void refresh()},[refCase])
  const points=base?.heatmap||[]
  const peak=Math.max(1,...points.map(b=>b[shade]))
  const left=fromUtc(a),right=fromUtc(b)
  const valid=Number.isSafeInteger(left)&&Number.isSafeInteger(right)&&left<=right
  const rows=d?.states.filter(v=>!kind||v.type===kind)??[]
  const kinds=Array.from(new Set(d?.states.map(v=>v.type)))
  const changed=d?.diff
  const [hover,over]=useState<number>()
  const info=hover===undefined?undefined:points[hover]
  const aliases=new Map<string,string>()
  const alias=(s:string)=>{
    if(!aliases.has(s))aliases.set(s,'H-'+String(aliases.size+1).padStart(3,'0'))
    return aliases.get(s)!
  }
  return <>
    <p className="muted">{t('按日志重建两个时刻的可见状态。最近一次观测无法证明进程仍在运行。空白时段表示未观测到记录。',
    'Compare observed states at two times. A past sighting does not prove a process is still running. Empty intervals indicate no observations.')}</p>
    {base&&<div className="heatBox" data-testid="density">
      <div className="inline">
        <h3>{t('证据分布','Evidence density')}</h3><div className="flex"/>
        <div className="segment">{([['count',t('观测','Events')],['gaps',t('缺口','Gaps')],['uncertain',t('不确定','Uncertain')],['hosts',t('主机','Hosts')]] as const)
          .map(([id,name])=><button key={id} data-action={'heat-'+id} aria-pressed={shade===id} onClick={()=>paint(id)}>{name}</button>)}</div>
      </div>
      <div className={'heatBars '+shade}>{points.map((bucket,i)=>{
        const value=bucket[shade],end=Math.min(bucket.end-1,base.last)
        return <button key={i} type="button" className="heatBin" title={utc(bucket.start)+' UTC · '+value}
          aria-label={utc(bucket.start)+' UTC · '+value}
          disabled={request.pending||end<base.first} onMouseEnter={()=>over(i)} onMouseLeave={()=>over(undefined)}
          onFocus={()=>over(i)} onBlur={()=>over(undefined)}
          aria-pressed={!!d&&d.at>=bucket.start&&d.at<bucket.end}
          onClick={()=>void refresh(end,Math.min(end,valid?left:base.first))}>
          <span style={{height:(value?10+90*Math.sqrt(value/peak):3)+'%',opacity:value?.4+.6*value/peak:.14}}/>
        </button>
      })}</div>
      <div className="inline small">
        {info?<><code>{stamp(info.start)}</code><span>UTC · {info[shade]}</span></>:<>
          <span>{utc(base.first).slice(0,19)}</span><div className="flex"/>
          <span>{t('点击选取时刻 B','Select interval for B')}</span><div className="flex"/>
          <span>{utc(base.last).slice(0,19)} UTC</span></>}
      </div>
    </div>}
    <form className="inline timePair" onSubmit={e=>{e.preventDefault();if(valid)void refresh(right,left)}}>
      <label>{t('时刻 A · UTC','Time A · UTC')}<input value={a} className="mono" onChange={e=>setA(e.target.value)} maxLength={26}/></label>
      <ArrowRight size={16}/><label>{t('时刻 B · UTC','Time B · UTC')}
        <input value={b} data-action="state-b" className="mono" onChange={e=>setB(e.target.value)} maxLength={26}/></label>
      <button className="primary" data-action="restore-state" disabled={!valid||request.pending}><GitCompareArrows/>{t('比较','Compare')}</button>
      <button type="button" className="icon" title={t('全部时段','Full period')} disabled={request.pending} onClick={()=>void refresh()}><RefreshCw/></button>
    </form>
    {base&&!valid&&<p className="warning">{t('按所示格式输入 UTC 时间，A 不能晚于 B。','Use the displayed UTC format. A must not follow B.')}</p>}
    <Status {...request}/>
    {d&&!request.pending&&changed&&<>
      {(d.truncated||d.uncertain>0)&&<p className="warning">
        {d.truncated?t('仅返回部分观测。','Limited observations. '):''}{t('不确定','Uncertain')} · {d.uncertain}</p>}
      <div className="scopeTools">
        {[['records',t('B 时刻状态','State B'),d.states.length],['diff',t('状态差异','State diff'),changed.details.length],
          ['edges',t('图差异','Graph diff'),changed.new_links.length+changed.lost_links.length]].map(([id,name,count])=>
            <button className="outline" data-action={'state-'+id} key={id} aria-pressed={view===id} onClick={()=>select(String(id))}>{name} · {count}</button>)}
        <div className="flex"/>
        {view==='records'&&<select aria-label={t('类型','Type')} value={kind} onChange={e=>filter(e.target.value)}>
          <option value="">{t('全部类型','All types')}</option>{kinds.map(k=><option key={k} value={k}>{typeName(k,t)}</option>)}
        </select>}
      </div>
      {view==='records'&&<div data-testid="states">
        {rows.map((r,i)=><button className="lineItem stateRow" key={i} onClick={()=>inspect(r.event_id)}>
          <span>{typeName(r.type,t)}</span>
          <span>{masked?alias(r.host):r.host}<small>{masked?label(r.event_id):abbreviated(r.key,46)}</small></span>
          <span className={r.uncertain?'warning':'linked'}>{typeName(r.status,t)}</span><code>{utc(r.t).slice(0,19)}</code><ChevronRight/>
        </button>)}
        {!rows.length&&<p className="muted">{t('此时刻尚无可重建的状态。','No states observed by this time.')}</p>}
      </div>}
      {view==='diff'&&<>
        <Metrics values={[[t('新增','Added'),changed.added.length],[t('移除','Removed'),changed.removed.length],[t('变化','Changed'),changed.changed.length]]}/>
        {changed.details.map((r,i)=><div className="lineItem" key={i}>
          <span>{typeName(r.change,t)} · {typeName(r.type,t)}<small>{masked?'#'+(i+1):abbreviated(r.key,30)}</small></span>
          {r.before?<Citation id={r.before} {...{p,label}}/>:'—'}<ArrowRight/>{r.after?<Citation id={r.after} {...{p,label}}/>:'—'}
        </div>)}
      </>}
      {view==='edges'&&<div data-testid="edge-diff">
        <Metrics values={[[t('新增边','Added links'),changed.new_links.length],[t('消失边','Removed links'),changed.lost_links.length]]}/>
        {[...changed.new_links,...changed.lost_links].map(([src,dst,kind],i)=>
          <div className="lineItem" key={i}><span className={i<changed.new_links.length?'linked':'warning'}>{i<changed.new_links.length?'+':'−'} {kind}</span>
            <Citation id={src} {...{p,label}}/><ArrowRight/><Citation id={dst} {...{p,label}}/></div>)}
      </div>}
    </>}
  </>
}

type Entity={id:string;event_id:string;type:string;label:string;scope:string;first:number;last:number;count:number}
type Atlas={truncated:boolean;observed:number;nodes:Entity[]
  links:{src:string;dst:string;kind:string;count:number;first:number;last:number;event_id:string}[]}

export function EntityView(p:Tools){
  const {t,refCase,masked,inspect}=p
  const req=useRequest<Atlas>(),d=req.data
  const [at,choose]=useState(''),[q,query]=useState(''),[kind,filter]=useState('')
  const [point,setTime]=useState(100)
  useEffect(()=>{void req.run('identities',refCase)},[refCase])
  const all=d?.nodes||[]
  const byID=new Map(all.map((n,i)=>[n.id,{...n,name:masked?typeName(n.type,t)+'-'+(i+1):n.label}]))
  const min=Math.min(...all.map(n=>n.first)),max=Math.max(...all.map(n=>n.last)),bound=Math.round(min+(max-min)*point/100)
  const active=Array.from(byID.values()).filter(n=>n.first<=bound)
  const pool=active.filter(n=>(!kind||n.type===kind)&&n.name.toLowerCase().includes(q.toLowerCase()))
  const selected=pool.find(n=>n.id===at)||pool[0]
  const links=d?.links.filter(n=>n.first<=bound&&(n.src===selected?.id||n.dst===selected?.id))??[]
  const pairs=links.map(l=>({...l,other:byID.get(l.src===selected.id?l.dst:l.src)}))
  const local=Array.from(new Set(pairs.map(x=>x.other).filter(x=>!!x))).slice(0,8)
  const focus=(v:string)=>{filter('');query('');choose(v)}
  return <>
    <p className="muted">{t('拖动滑块，只显示在该时刻前首次出现的实体和关联。次数及起止时间按本次检索的全时段统计。关联只作线索。',
      'Reveal entities and links by first observation. Counts and dates cover the full retrieval window. Associations are leads only.')}</p>
    <Status {...req}/>
    {d&&<>
      <Metrics values={[[t('观测','Events'),d.observed],[t('当前实体','Visible entities'),active.length],[t('当前关联','Visible links'),d.links.filter(l=>l.first<=bound).length]]}/>
      {d.truncated&&<p className="warning">{t('仅显示部分观测。','Observations truncated.')}</p>}
      {!all.length?<p className="muted">{t('没有可关联的实体。','No entities found.')}</p>:<>
        <div className="inline sliderRow"><input type="range" data-action="atlas-time" min={0} max={100} value={point} onChange={e=>setTime(Number(e.target.value))}
          aria-label={t('首次出现时间','First seen by')}/><code>{utc(bound)} UTC</code></div>
        <div className="entityPair" data-testid="atlas">
          <div>
            <div className="inline entitySearch"><Search size={15}/><input placeholder={t('筛选实体','Filter entities')} value={q} onChange={e=>query(e.target.value)}/>
              <select aria-label={t('类型','Entity type')} value={kind} onChange={e=>filter(e.target.value)}>
                <option value="">{t('全部','All')}</option>{[...new Set(all.map(n=>n.type))].map(k=><option key={k} value={k}>{typeName(k,t)}</option>)}</select>
            </div>
            <div className="entityList">{pool.map((n,i)=>
              <button className="lineItem" key={i} onClick={()=>choose(n.id)} aria-pressed={selected?.id===n.id}>
                <Globe/><span>{abbreviated(n.name,24)}<small>{typeName(n.type,t)} · {n.count}</small></span><ChevronRight/>
              </button>)}</div>
          </div>
          {selected?<div>
            <div className="radial">
              <svg viewBox="0 0 500 296" aria-hidden="true" preserveAspectRatio="none">
                <ellipse cx="250" cy="148" rx="175" ry="108" stroke="var(--outline)" strokeDasharray="3 5" fill="none"/>
                {local.map((e,i)=>
                  <path key={i} d={`M250 148 L`+(250+175*Math.cos(2*Math.PI*i/local.length))+','+(148+108*Math.sin(2*Math.PI*i/local.length))}
                   stroke="var(--accent)" strokeOpacity=".45" fill="none"/>)}
              </svg>
              {local.map((n,i)=>n&&<button key={i} type="button" style={{left:(50+35*Math.cos(2*Math.PI*i/local.length))+'%',top:(50+36.49*Math.sin(2*Math.PI*i/local.length))+'%'}}
                onClick={()=>focus(n.id)} title={n.name}>{abbreviated(n.name,13)}<small>{typeName(n.type,t)}</small></button>)}
              <button aria-current="true" onClick={()=>focus(selected.id)} title={selected.name}>{abbreviated(selected.name,15)}<small>{typeName(selected.type,t)}</small></button>
            </div>
            <div className="bookends"><button type="button" className="cite" onClick={()=>inspect(selected.event_id)}>{selected.name}<ChevronRight/></button><code> {links.length} {t('条关联','links')}</code></div>
            <small>{utc(selected.first)} → {utc(selected.last)} UTC</small>
            {local.length===8&&<p className="muted">{t('图中最多 8 个相邻实体，下方列出全部关联。','The map shows up to eight neighbors. See all links below.')}</p>}
            {pairs.map((l,i)=><button key={i} className="lineItem" onClick={()=>inspect(l.event_id)}>
              <span>{l.src===selected.id?'→':'←'} {l.other?.name||t('边界外','Outside window')}<small>{l.kind} · {l.count}</small></span><ChevronRight/>
            </button>)}
          </div>:<p className="muted">{t('无匹配项','No matches')}</p>}
        </div>
      </>}
    </>}
  </>
}

type Hypothesis={id:string;title:string;support:string[];against:string[];gaps:string[]
  balance:number;initial:number;mixed:string[];impact:{event_id:string;delta:number}[]}
type Choices=Pick<Hypothesis,'title'|'support'|'against'|'gaps'>
type Result={observed:number;impact_truncated:boolean;tested:number;truncated:boolean;removed:string[];hypotheses:Hypothesis[]}
const signed=(value:number)=>value>0?'+'+value:String(value)
export function Theories(p:Tools){
  const {t,trace,refCase}=p, label=labels(p)
  const request=useRequest<Result>(),d=request.data
  const [custom,save]=useState<Choices[]>([]),[title,name]=useState(''),[gaps,note]=useState('')
  const [evidence,vote]=useState<Map<string,string>>(new Map())
  const [exclude,omit]=useState<string[]>([]),[pos,choose]=useState(0)
  const inventory=useRequest<{sources:{kind:string;source_id:string;rows:number}[]}>()
  const [sources,removeSources]=useState<string[]>([]),[showSources,expand]=useState(false)
  const [editor,toggle]=useState(false)
  const theories=d?.hypotheses??[],selected=theories[pos]
  const update=async(ex:string[],list:Choices[],target?:number,src=sources)=>{
    const r=await request.run('hypotheses',{...refCase,exclude:ex,exclude_sources:src,custom:list,language:t('zh','en')})
    if(!r)return false
    omit(ex);removeSources(src);save(list);choose(Math.max(0,Math.min(r.hypotheses.length-1,target??pos)))
    return true
  }
  useEffect(()=>{void update([],[],0,[])},[refCase])
  const add=async()=>{
    const list=(kind:string)=>[...evidence].filter(e=>e[1]===kind).map(e=>e[0])
    const extra={title:title.trim(),gaps:gaps.split('\n').map(v=>v.trim()).filter(Boolean),support:list('support'),against:list('against')}
    if(await update(exclude,[...custom,extra],theories.length)){
      name('');note('');vote(new Map());toggle(false)
    }
  }
  return <>
    <p className="muted">{t('净值为支持条数减去矛盾条数。一个事件可出现在多项假设中。移除记录只影响这次推演，不更改证据。',
      'Balance counts supporting observations minus contradicting ones. Events can inform several hypotheses. Exclusions affect this exercise only.')}</p>
    <div className="inline">
      <span className="count">{d?.observed??'–'} {t('条观测','observations')}</span>
      {d?.truncated&&<span className="warning">{t('部分观测','Limited sample')}</span>}
      <div className="flex"/>
      {(exclude.length>0||sources.length>0)&&<button className="outline" data-action="restore-evidence" disabled={request.pending} onClick={()=>void update([],custom,pos,[])}>
        <RefreshCw/>{t('恢复移除项','Restore')} · {d?.removed.length}</button>}
      <button className="outline" data-action="source-options" aria-pressed={showSources}
        onClick={()=>{if(!showSources&&!inventory.data)void inventory.run('center',pinned(p));expand(!showSources)}}>
        {t('按来源排除','Exclude sources')} · {sources.length}</button>
      <button className="outline" data-action="theory-compose" disabled={request.pending||custom.length>=12} onClick={()=>toggle(!editor)}>
        {editor?<X/>:<CirclePlus/>}{editor?t('收起','Close'):t('自定义假设','New hypothesis')}</button>
    </div>
    <Status {...request}/>
    {showSources&&<div className="choiceList">
      <p className="muted">{t('只在记录的所有来源被排除时才移除该记录。','An observation is omitted only when all its sources are excluded.')}</p>
      <Status {...inventory}/>
      {inventory.data?.sources.map(({kind,source_id:id,rows})=>{
        const off=sources.includes(id)
        return <button className="lineItem" key={id} data-action="exclude-source" disabled={request.pending||(!off&&sources.length>=128)}
          aria-pressed={off} onClick={()=>void update(exclude,custom,pos,off?sources.filter(x=>x!==id):[...sources,id])}>
          <span>{kind} · {rows} {t('行','rows')}</span><code>{id.slice(0,16)}</code>
          {off?t('已排除，点击恢复','Excluded · restore'):t('排除','Exclude')}</button>
      })}
    </div>}
    {editor?<form className="v3Editor" onSubmit={e=>{e.preventDefault();void add()}}>
      <label>{t('假设名称','Working hypothesis')}<input maxLength={180} required value={title} data-action="theory-name" onChange={e=>name(e.target.value)}/></label>
      <div className="ledger">{trace.events.map((v,i)=>
        <div className="inline ballot" key={i}><span>{label(v.id)}</span><div className="flex"/><div className="segment">
          {[['support',t('支持','For')],['against',t('矛盾','Against')],['',t('无关','Neither')]].map(([id,name])=>
            <button type="button" key={id} data-action={'vote-'+id} aria-pressed={(evidence.get(v.id)??'')===id}
              onClick={()=>vote(new Map(evidence).set(v.id,id))}>{name}</button>)}
        </div></div>)}</div>
      <label>{t('待补充证据，每行一项','Missing evidence, one item per line')}
        <textarea rows={2} value={gaps} onChange={e=>note(e.target.value)} maxLength={160}/></label>
      <div className="inline"><button className="primary" data-action="theory-add" disabled={request.pending||!title.trim()||![...evidence.values()].some(Boolean)}>
        {t('加入对比','Compare')}</button><small className="muted">{t('自定义内容仅在本次工作台保留。','Custom entries last until the workbench closes.')}</small></div>
    </form>:d&&<div className="duo theoryGrid" data-testid="theories">
      <div>{theories.map((h,i)=>{
        const size=Math.max(h.support.length,h.against.length,1)
        return <button className="detection hypothesis" key={h.id} aria-pressed={i===pos} onClick={()=>choose(i)}>
          <div className="inline"><strong>{h.title}</strong><div className="flex"/><code>{signed(h.balance)}</code></div>
          <div className="balance"><i style={{width:50*h.against.length/size+'%'}}/><i style={{width:50*h.support.length/size+'%'}}/></div>
          <div className="inline"><small>{t('矛盾','Against')} · {h.against.length}</small><span className="flex"/>
            <small>{t('支持','For')} · {h.support.length}</small></div>
        </button>
      })}</div>
      {selected&&<div>
        <h3>{selected.title}</h3>
        <Metrics values={[[t('初始净值','Initial'),signed(selected.initial)],[t('当前净值','Current'),signed(selected.balance)],[t('缺口','Gaps'),selected.gaps.length]]}/>
        {([['support',t('支持观测','Supporting')],['against',t('矛盾观测','Contradicting')],['mixed',t('正反混合','Mixed')]] as const).map(([k,title])=>
          (k!=='mixed'||selected[k].length>0)&&<div key={k}><h4>{title} · {selected[k].length}</h4><ReferenceList {...{p,label}} ids={selected[k]}/></div>)}
        {selected.gaps.map((g,i)=><p className="muted" key={i}>· {g}</p>)}
        {!!selected.impact.length&&<h4>{t('移除单条记录的影响','Effect of one exclusion')}</h4>}
        {d.impact_truncated&&<small className="warning">{t('单条移除测试只覆盖前','Exclusion sensitivity tested on the first')} {d.tested} {t('条候选观测','candidates')}</small>}
        {selected.impact.map(({event_id,delta},i)=>
          <div className="lineItem" key={i}><span>{label(event_id)}</span>
            <code className={delta<0?'warning':'linked'}>Δ {signed(delta)}</code>
            <button className="outline" data-action="omit-evidence" disabled={request.pending||exclude.length>=256||exclude.includes(event_id)}
              onClick={()=>void update([...exclude,event_id],custom)}><Minus/>{t('移除','Exclude')}</button>
          </div>)}
      </div>}
    </div>}
  </>
}
