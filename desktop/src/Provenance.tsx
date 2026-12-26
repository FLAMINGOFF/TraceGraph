import {useEffect, useState} from 'react'
import {Check, ChevronRight, FileCheck2, LockKeyhole, Play, RefreshCw, Search, ShieldCheck} from 'lucide-react'
import {Metrics,Tools,Status,useRequest,pinned,labels,ReferenceList} from './Desk'
import {abbreviated,opInfo,utc} from './model'

type Activity={seq:number;at:number;action:string;run_id?:string;snapshot_id:string;operator?:string}
type Report={
  dna:string;verified:boolean;sources:{kind:string;sha256:string;rows:number;bytes:number}[];events:number
  operations:Record<string,number>;activity:Activity[];activity_limited:boolean;scanned:number;sensitive:Record<string,number>
}
type Recorded={action:string;snapshot_id:string;run_id:string;verified:boolean;events:number;links:number}
const sum=(d:Record<string,number>)=>Object.values(d).reduce((a,b)=>a+b,0)
const bytes=(n:number)=>n<1024?n+' B':n<1024*1024?(n/1024).toFixed(1)+' KiB':(n/1024/1024).toFixed(2)+' MiB'
function useCenter(p:Tools){
  const request=useRequest<Report>()
  const refresh=()=>{void request.run('center',pinned(p))}
  useEffect(refresh,[p.refCase])
  return {...request,refresh}
}
function Counts({counts}:{counts:Record<string,number>}){
  const peak=Math.max(...Object.values(counts),1)
  return <div className="distribution">
    {Object.entries(counts).sort((a,b)=>b[1]-a[1]).map(([k,v])=>
      <div className="miniBar inline" key={k}><span>{k}</span><i><b style={{width:(100*v/peak)+'%'}}/></i><code>{v}</code></div>)}
  </div>
}

export function Center(p:Tools){
  const {t}=p,request=useCenter(p),d=request.data
  return <>
    <Status {...request}/>
    {d&&<div data-testid="center">
      <div className="inline caseSeal">
        <FileCheck2 size={33}/>
        <div><h3>{t('证据集合指纹','Evidence DNA')}</h3><code>{d.dna}</code></div>
        <div className="flex"/>
        <span className={d.verified?'badge':'warning'}>{d.verified?t('核验通过','Verified'):t('未通过','Unverified')}</span>
        <button className="icon" onClick={request.refresh} disabled={request.pending} title={t('刷新','Refresh')}><RefreshCw/></button>
      </div>
      <p className="muted">{t('指纹用于比对证据集合。共享前请检查摘要和案件代号。查看报告签名请使用「签名与核验」。',
        'Compare evidence sets by fingerprint. Review digests and case identifiers before sharing. Use Sign & verify for signed reports.')}</p>
      <Metrics values={[[t('输入来源','Sources'),d.sources.length],[t('观测事件','Events'),d.events],
        [t('输入大小','Size'),bytes(d.sources.reduce((a,b)=>a+b.bytes,0))],
        [t('审计条目','Activity'),d.activity.length+(d.activity_limited?'+':'')]]}/>
      <h4>{t('来源清单','Source inventory')}</h4>
      {d.sources.map((s,i)=><details className="sourceRow" key={i}>
        <summary><code>{s.kind}</code> · {s.rows} {t('行','rows')} · {bytes(s.bytes)}
          <code>{abbreviated(s.sha256)}</code></summary>
        <code>SHA-256 · {s.sha256}</code>
      </details>)}
      <div className="twinPlots">
        <div>
          <h4>{t('动作分布','Operation counts')}</h4>
          <Counts counts={Object.fromEntries(Object.entries(d.operations).map(([k,v])=>[opInfo(k,t).label+' · '+k,v]))}/>
        </div>
        <div>
          <h4>{t('潜在敏感项','Potentially sensitive fields')} · {sum(d.sensitive)}</h4>
          <small>{t('当前查询扫描事件','Events scanned in this query')} · {d.scanned}</small>
          <Counts counts={d.sensitive}/>
          <p className="muted">{t('分类可能遗漏敏感信息。请在「隐私检查」中复核计划分享的文字。',
            'Sensitive fields can be missed. Review text before sharing in Privacy.')}</p>
        </div>
      </div>
      <details>
        <summary>{t('团队协作与异地交接','Team and remote handoff')}</summary>
        <p className="muted">{t('在案件管理中启用加密、分派任务和管理成员。远程协作需单独配置命令行工具。桌面端默认不会上传案件或开放网络端口。',
          'Protect cases, assign work and manage membership in Case manager. Remote work requires a separate command-line setup. The desktop app does not upload cases or open a listening port by default.')}</p>
      </details>
    </div>}
  </>
}
export function Replay(p:Tools){
  const {t,masked}=p,request=useCenter(p),replay=useRequest<Recorded>()
  const [seq,select]=useState<number>()
  const [filter,change]=useState(true), [verb,choose]=useState('')
  const out=replay.data,d=request.data
  const entries=d?.activity.filter(a=>(!filter||a.run_id)&&(!verb||verb===a.action))??[]
  const item=entries.find(i=>i.seq===seq)??entries[0]
  return <>
    <p className="muted">{t('按审计顺序查看调查过程。选择有关联查询的步骤以重放固定快照。导出、成员变更和其他写入不会重复执行。',
      'Step through recorded activity. Replay a linked query against its snapshot. Exports, membership changes and writes will not run again.')}</p>
    <Status {...request}/>
    {d&&<>
      <div className="scopeTools">
        <button className="outline" aria-pressed={filter} onClick={()=>{change(!filter);select(undefined);replay.clear()}}>
          {filter&&<Check/>}{t('有关联查询','Linked runs')}</button>
        <select value={verb} aria-label={t('操作类型','Action')} onChange={e=>{choose(e.target.value);select(undefined);replay.clear()}}>
          <option value="">{t('全部操作','All actions')}</option>
          {[...new Set(d.activity.map(v=>v.action))].map(v=><option key={v}>{v}</option>)}
        </select>
        <div className="flex"/><button className="outline" disabled={request.pending} onClick={()=>{request.refresh();replay.clear()}}><RefreshCw/>{t('刷新','Refresh')}</button>
      </div>
      {d.activity_limited&&<p className="warning">{t('仅显示 300 条记录。','Showing a subset of 300 entries.')}</p>}
      <div className="duo replayLog">
        <div className="ledger" data-testid="activity">
          {entries.map(a=><button className="lineItem" key={a.seq} disabled={replay.pending}
            aria-pressed={a.seq===item?.seq} onClick={()=>{select(a.seq);replay.clear()}}>
            <code>#{a.seq}</code>
            <span>{a.action}<small>{utc(a.at*1000).slice(0,19)} UTC</small></span><ChevronRight/>
          </button>)}
        </div>
        {item?<div>
          <h3>#{item.seq} · {item.action}</h3>
          <dl className="activityList">
            <dt>{t('成员','Operator')}</dt><dd>{masked?'•••':item.operator||t('本机','Local')}</dd>
            <dt>{t('快照','Snapshot')}</dt><dd>{item.snapshot_id&&abbreviated(item.snapshot_id,32)}</dd>
            <dt>{t('查询','Run')}</dt><dd>{item.run_id?abbreviated(item.run_id,32):'—'}</dd>
          </dl>
          <button className="primary" data-action="replay-step" disabled={!item.run_id||replay.pending||!d.verified}
            onClick={()=>{select(item.seq);replay.clear();void replay.run('playback',{...pinned(p),seq:item.seq})}}>
            <Play/>{t('重放并核对','Replay & compare')}</button>
          <Status {...replay}/>
          {out&&<div className="receipt" data-testid="step-result"><h3 className={out.verified?'linked':'warning'}>
            <ShieldCheck size={15}/>{out.verified?t('已重放，摘要一致','Replay matched'):t('未确认','Unconfirmed')}</h3>
            <Metrics values={[[t('事件','Events'),out.events],[t('关系','Links'),out.links]]}/>
          </div>}
        </div>:<p className="muted">{t('无匹配操作。','No matching actions.')}</p>}
      </div>
    </>}
  </>
}
export function Privacy(p:Tools){
  const {t}=p
  const request=useRequest<{text:string;counts:Record<string,number>}>(),d=request.data
  const [draft,set]=useState('')
  const [checked,review]=useState(false)
  return <>
    <div className="inline caseSeal"><LockKeyhole/>
      <div><strong>{t('本地脱敏预览','Local redaction preview')}</strong>
        <p>{t('此工具只改写下方的文字副本。不会替换原日志。','Only the text copy below is transformed. Original logs stay intact.')}</p></div>
    </div>
    <p className="muted">{t('避免粘贴密钥或密码。导出前仍需人工复核。对外报告建议选择精简模式，签名报告仍包含摘要。',
      'Do not paste secrets or passwords. Review manually before export. Prefer minimal reports for sharing. Signed reports still include digests.')}</p>
    <form className="duo" onSubmit={e=>{e.preventDefault();review(false);void request.run('redact',{text:draft})}}>
      <div>
        <label>{t('需要检查的文字','Text to review')}
          <textarea required maxLength={4000} rows={8} data-action="privacy-text" value={draft} spellCheck={false} autoComplete="off"
            onChange={e=>{set(e.target.value);request.clear();review(false)}}/></label>
        <div className="inline"><button className="primary" data-action="redact-draft" disabled={request.pending||!draft.trim()}>
          <Search/>{t('检查并遮盖','Redact')}</button>
          <button className="outline" type="button" onClick={()=>{set('');request.clear();review(false)}}>{t('清空','Clear')}</button>
        </div>
        <Status {...request}/>
      </div>
      <div>
        <label>{t('脱敏结果','Redacted text')}
          <textarea rows={8} readOnly data-testid="scrubbed" value={d?.text||''} spellCheck={false}/></label>
        {d&&<>
          <Counts counts={d.counts}/>
          <label className="tick"><input type="checkbox" checked={checked} onChange={e=>review(e.target.checked)}/>
            {t('我已检查未识别的敏感信息','I checked for overlooked sensitive data')}</label>
          {checked&&<p className="linked">{t('已人工复核，可选中文字复制。','Manual review recorded for this preview. Select text to copy.')}</p>}
        </>}
      </div>
    </form>
  </>
}
type Group={kind:string;weight:number;events:string[];other_events:string[];reason:string}
export function Cluster(p:Tools){
  const {t,cases,current,masked}=p
  const peers=cases.filter(c=>!c.locked&&c.case_id!==current.case_id)
  const [other,choose]=useState(peers[0]?.case_id||'')
  const [at,select]=useState(0)
  const req=useRequest<{clusters:Group[];truncated:boolean}>(),d=req.data,group=d?.clusters[at]
  const label=labels(p)
  return <>
    <p className="muted">{t('按共有特征查找待复核的事件簇。多个案件中出现相同痕迹无法单独证明来源相同。',
      'Group events by shared features. Matching traces across cases do not establish a common origin.')}</p>
    {!peers.length?<p className="muted">{t('请先建立另一案件，或从已解锁的案件查看其他普通案件。','Create another case or compare an unlocked case against another unprotected case.')}</p>:<>
      <div className="inline">
        <select aria-label={t('对比案件','Other case')} value={other} onChange={e=>{choose(e.target.value);req.clear();select(0)}}>
          {peers.map(c=><option key={c.case_id}>{c.case_id}</option>)}
        </select><button className="primary" data-action="clusters" disabled={!other||req.pending}
          onClick={()=>{select(0);void req.run('clusters',{...pinned(p),other_case_id:other})}}>{t('聚类','Cluster')}</button>
        <Status {...req}/>
      </div>
      {d&&<div data-testid="clusters">
        <div className="bookends"><h3>{d.clusters.length} {t('个候选簇','candidate groups')}</h3>
          {d.truncated&&<span className="warning">{t('有截断','Truncated')}</span>}</div>
        {group&&<div className="duo">
          <div className="ledger">{d.clusters.map((g,i)=>
            <button className="lineItem" aria-pressed={at===i} key={i} onClick={()=>select(i)}>
              <span>#{i+1} · {g.kind}</span><code>{g.weight}</code><ChevronRight/>
            </button>)}</div>
          <div>
            <h3>{group.kind} · {t('权重','Weight')} {group.weight}</h3>
            {!masked&&<p className="muted">{group.reason}</p>}
            <h4>{current.case_id} · {group.events.length}</h4>
            <ReferenceList ids={group.events} {...{p,label}}/>
            <h4>{other} · {group.other_events.length}</h4>
            <p className="muted">{t('另一案件的事件不在此处展开。请在原案中独立复核。',
              'Events in the second case stay closed. Review them in their own case.')}</p>
          </div>
        </div>}
      </div>}
    </>}
  </>
}
