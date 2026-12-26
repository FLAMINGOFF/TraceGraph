import {useEffect,useState} from 'react'
import {Status,Tools,useRequest} from './Desk'
import {abbreviated,relation,utc} from './model'
import {Chronicle,frameArgs} from './Chronology'
import './chrono7.css'

type Result={
  revisions:{id:string;created:number;at:number;author?:string;reason?:string;limited:boolean;parent:string|null;receipts:string[]}[]
  selected:string;head:string;affected:number;claims:{id:string;status:string;kind:string;rule:string;refs:string[]}[]
}

export function ChronoReports({p,book,index,close,choose}:{p:Tools;book:Chronicle;index:number;close:()=>void;choose:(id:string)=>void}){
  const {t}=p
  const history=useRequest<Result>(),save=useRequest<{count:number;id:string}>()
  const [reason,setReason]=useState('')
  const then=book.clock.sid!==p.refCase.snapshot_id
  const args=frameArgs(p,book.offset,then?book.clock.seq??undefined:undefined,book.times[index])
  const open=(revision?:string)=>{history.clear();setReason('');void history.run('v7',{...args,action:'history',revision})}
  useEffect(()=>{if(!then)open()},[])
  const data=history.data
  const busy=history.pending||save.pending
  const write=async(action:'save'|'review')=>{
    const row=await save.run('v7',{...args,action,head:data?.head,revision:data?.selected,reason,
      affected:data?.claims.filter(c=>c.status!=='retained').map(c=>c.id)})
    if(row&&!then)open(row.id)
  }
  const status:Record<string,string>={
    retained:t('仍支持','Supported'),missing:t('观测缺失','Missing'),evidence_changed:t('证据已变','Evidence changed'),
    unsupported:t('关系失去依据','Link unsupported'),rules_changed:t('规则已变','Rule changed')
  }
  const item=data?.revisions.find(r=>r.id===data.selected)
  const revised=data?.revisions.some(r=>r.parent===data.selected)
  const ids=new Map(book.rows.filter(r=>r.frame<=index).map(r=>[r.id,r]))
  return <div className="v7ChronoReports" data-testid="command-revisions">
    <h3>{t('结论复核','Claim review')}<div className="flex"/><button className="outline" onClick={close}>{t('返回','Back')}</button></h3>
    <p>{t('冻结本页当前帧的关系和观测，优先记录关系，最多 128 项。仅复查起始时间和严格模式相同、截止时间不晚于此帧的版本。','Freeze this frame, up to 128 links then observations on this page. Earlier revisions must have the same start and strict mode.')}</p>
    <button data-action="command-save-revision" className="primary" disabled={busy} onClick={()=>void write('save')}>
      {t('保存独立基线','Save a baseline')}</button>
    <Status {...save}/><Status {...history}/>
    {save.data&&<p role="status">{t('已保存','Saved')} {save.data.id.slice(0,9)} · {save.data.count}</p>}
    {then&&<p>{t('切回当前快照的末帧以核查新证据。','Check new evidence on the last frame of the current snapshot.')}</p>}
    {data&&!item&&<p>{t('暂无相符版本','No matching revisions')}</p>}
    {data&&item&&<>
      <select aria-label={t('结论版本','Revision')} value={item.id} disabled={busy} onChange={e=>open(e.target.value)}>
        {data.revisions.map(r=><option key={r.id} value={r.id}>{r.id.slice(0,7)} · {utc(r.created).slice(0,19)}</option>)}
      </select>
      <small>{utc(item.at)} UTC · {item.author} {item.reason}</small>
      {item.limited&&<p className="warning">{t('部分基线','Partial baseline')}</p>}
      {item.receipts.map(d=><p key={d}>{t('关联签名包','Related signed bundle')} {abbreviated(d,21)}</p>)}
      <h3>{t('需复核','For review')} {data.affected} / {data.claims.length}</h3>
      {revised?<p>{t('此版已有修订，原件保留。','Superseded. Original retained.')}</p>:data.affected>0&&<>
        <input placeholder={t('撤回原因','Withdrawal reason')} autoComplete="off" value={reason} maxLength={120} onChange={e=>setReason(e.target.value)}/>
        <button className="outline" disabled={busy||!reason.trim()} onClick={()=>void write('review')}>
          {t('确认撤回受影响项并生成新版','Withdraw affected items in a new revision')}</button>
      </>}
      {[...data.claims].sort((a,b)=>Number(a.status==='retained')-Number(b.status==='retained')).map((c,i)=><div key={c.id}>
        <strong className={c.status==='retained'?'linked':'warning'}>{status[c.status]}</strong>
        <p>{c.kind==='observation'?t('观测','Observation'):relation(c.kind,t)} · {c.rule}</p>
        {c.refs.map((k,j)=><button className="outline" key={k} disabled={!ids.has(k)} onClick={()=>{close();choose(k)}}>
          {ids.get(k)?.name??(p.masked?'Δ'+(i+1)+'.'+(j+1):abbreviated(k,16))}</button>)}
      </div>)}
    </>}
  </div>
}
