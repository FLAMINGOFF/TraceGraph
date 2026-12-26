import {useEffect,useState} from 'react'
import {FlaskConical, Save, RefreshCw} from 'lucide-react'
import {Tools,Metrics,ReferenceList,Status,pinned,labels,useRequest} from './Desk'
import './lab7.css'

type Revision={id:string,baseline:string,timestamp:number,ruleset:string,state:string}
type Score={hits:number,exercised:number,rules:{id:string,hits:number}[],tp:number,fp:number,fn:number,tn:number}
type Test={revisions:Revision[],saved:string|null,state:string,known:number,total:number,truncated:boolean,
  ruleset:string,baseline:Score,candidate:Score,errors:Record<string,{fp?:number,fn?:number}>,
  corrections:Record<string,{count:number,ids:string[]}>}
type Study={temporal_scored:number,temporal_cut:number,retrospective_scored:number,retrospective_alerts:number,
  drift:{js:number|null,train_known:number,holdout_known:number}|null,channel:string,truncated:boolean,
  explanations:{target:string,supporting:string[],kind:string,count:number,score:number,delta:number|null}[],
  motifs:{before:string,after:string,kind:string,n:number,denominator:number,pair:string[],contrast:null|{sources:number,strata:number,difference:number,p:number}}[]}
const example = `title: Read and send review
id: local-activity
logsource:
  product: ecar
detection:
  selection:
    op: [read, send]
  condition: selection`

export function Lab7(p:Tools){
  return <LabPanel key={JSON.stringify([pinned(p),p.masked])} {...p}/>
}
function LabPanel(p:Tools){
  const {t}=p,label=labels(p)
  const copy=useRequest<{yaml:string}>()
  const history=useRequest<{revisions:Revision[]}>(),test=useRequest<Test>(),study=useRequest<Study>()
  const [revs,setRevs]=useState<Revision[]>([]),[old,base]=useState(''),[next,candidate]=useState('')
  const [loaded,setLoaded]=useState(false),[yaml,edit]=useState(example)
  const args={...pinned(p),section:'lab',masked:p.masked}
  const reload=async()=>{
    setLoaded(false)
    const data=await history.run('v7',{...args,action:'history'})
    if(data){setRevs(data.revisions);setLoaded(true)}
  }
  useEffect(()=>{void reload()},[])
  const run=async(save:boolean)=>{
    const payload=next?{candidate:next}:{yaml}
    test.clear()
    const result=await test.run('v7',{...args,action:save?'save_rules':'compare',
      baseline:old,...payload,expected:revs[0]?.id??''})
    if(result)setRevs(result.revisions)
  }
  const copyRevision=async()=>{
    const r=await copy.run('v7',{...args,action:'copy_rules',candidate:next})
    if(r){base(next);candidate('');edit(r.yaml);test.clear();copy.clear()}
  }
  const busy=history.pending||test.pending||study.pending||copy.pending
  const d=test.data,s=study.data
  const options=revs.map((r,i)=><option key={r.id} value={r.id}>
    v{revs.length-i} · {r.ruleset.slice(0,9)} · {new Date(r.timestamp*1000).toLocaleDateString()}</option>)
  const names:Record<string,string>={added:t('新增命中','Added'),removed:t('不再命中','Removed'),
    regression:t('新增错误','Regressions'),fixed:t('纠正','Fixed'),fp:t('误报','False positive'),fn:t('漏报','Miss')}
  return <section className="tgLab7">
    <div className="inline"><h3>{t('规则版本对照','Rule revisions')}</h3><div className="flex"/>
      <button className="outline" disabled={busy} onClick={reload}><RefreshCw/>{t('刷新版本','Refresh')}</button>
      <Status {...history}/></div>
    <p>{t('在当前查询内回测 Sigma 子集。保存为案件内的实验版本，保留之前的规则，不启用告警。仅将两名复核者一致的裁决用于评估。','Replay supported Sigma rules on this query. Saved revisions remain local and inactive. Only agreed independent votes count toward errors.')}</p>
    <div className="tgLabBranches">
      <label>{t('对照','Baseline')}<select disabled={busy} value={old} onChange={e=>{base(e.target.value);test.clear()}}>
        <option value="">{t('内置规则','Built-in rules')}</option>{options}</select></label>
      <label>{t('候选','Candidate')}<select disabled={busy} value={next} onChange={e=>{candidate(e.target.value);test.clear()}}>
        <option value="">{t('编辑新版本','New revision')}</option>{options}</select></label>
    </div>
    {!next&&<textarea spellCheck={false} value={yaml} disabled={busy} aria-label="Sigma YAML" maxLength={65536}
      onChange={e=>{edit(e.target.value);test.clear()}}/>}
    <div className="inline">
      <button className="primary" data-action="lab7-run" disabled={busy||!loaded||(!next&&!yaml.trim())}
        onClick={()=>run(false)}><FlaskConical/>{t('回测对照','Compare')}</button>
      {!next&&<button className="outline" data-action="lab7-save" disabled={busy||!d||!!d.saved||!loaded}
        onClick={()=>run(true)}><Save/>{t('保存实验版本','Save revision')}</button>}
      {!!next&&!p.masked&&<button className="outline" disabled={busy} onClick={copyRevision}>
        {t('复制至编辑器并设为对照','Edit copy and set as baseline')}</button>}
      <Status {...copy}/><Status {...test}/>
    </div>
    {d&&<section className="tgLabCard" data-action="lab7-result">
      <div className="inline"><strong>{t('已复核','Reviewed')} {d.known} / {d.total}</strong>
        <span className={d.state==='regression'?'warning':'muted'}>{d.state==='regression'?t('存在新增错误','Regression'):
          d.state==='insufficient'?t('标签不足','Insufficient labels'):t('未新增错误','No new errors')}</span>
        <div className="flex"/><code>{d.saved&&t('已保存 · ','Saved · ')}{d.ruleset.slice(0,12)}</code></div>
      {d.truncated&&<p className="warning">{t('当前查询截断。','The query was truncated.')}</p>}
      <table><thead><tr><th>{t('版本','Version')}</th><th>{t('触发规则','Rules hit')}</th>
        <th>{t('命中事件','Hits')}</th><th>TP</th><th>FP</th><th>TN</th><th>FN</th></tr></thead>
        <tbody>{[d.baseline,d.candidate].map((r,i)=><tr key={i}>
          <th>{i?t('候选','Candidate'):t('对照','Baseline')}</th><td>{r.exercised} / {r.rules.length}</td>
          <td>{r.hits}</td>{[r.tp,r.fp,r.tn,r.fn].map((n,j)=><td key={j}>{d.known?n:'—'}</td>)}</tr>)}</tbody></table>
      <div className="tgLabPills">{d.candidate.rules.map(r=><code key={r.id}>{r.id} · {r.hits}</code>)}</div>
      {Object.entries(d.errors).map(([k,v])=><p key={k}>{k} · FP {v.fp??0} · FN {v.fn??0}</p>)}
      {Object.entries(d.corrections).map(([k,row])=><details key={k}><summary>{names[k]} · {row.count}
        {row.count>row.ids.length&&t('（显示前 24）',' (first 24)')}</summary>
        <ReferenceList ids={row.ids} p={p} label={label}/></details>)}
    </section>}
    <div className="inline"><h3>{t('时序与依赖假设','Temporal hypotheses')}</h3><div className="flex"/>
      <button className="outline" data-action="lab7-study" disabled={busy}
        onClick={()=>{study.clear();void study.run('v7',{...args,action:'study'})}}>
        {t('分析当前图','Analyze graph')}</button><Status {...study}/></div>
    {s&&<section className="tgLabCard" data-action="lab7-analysis">
      <Metrics values={[[t('祖先模型已评分','Temporal scores'),s.temporal_scored],
        [t('前后动作分布差异 JS','Action drift JS'),s.drift?.js?.toFixed(3)??'—'],
        [t('回溯实验分支','Retrospective'),s.channel],[t('超阈值 / 已评分','Flagged / scored'),s.retrospective_alerts+' / '+s.retrospective_scored]]}/>
      {s.truncated&&<p className="warning">{t('只分析已返回的局部图。','Limited to the returned subgraph.')}</p>}
      <p>{t('模型用合成数据训练。按现有关系生成待核查假设，actor 为候选。每项列出此后继在同类前序、同类关系中的占比与一个例子。','Synthetic training. Hypotheses use existing links only. Actor links are tentative. Each row shows support among matching origins and relation types, with one example.')}</p>
      {s.motifs.map((r,i)=><details key={i}><summary>{r.before} → {r.after} · {r.kind}　{r.n} / {r.denominator}</summary>
        <p>{r.contrast?t('按主机和来源分层，对照其他前序操作。仅供探索，不能证明因果。',
          'Matched by host and source type against other preceding operations. Exploratory only.'):t('缺少同组对照。','No matched controls.')}
          {r.contrast&&<code> n={r.contrast.sources} · Δ {(100*r.contrast.difference).toFixed(1)} pp · p={r.contrast.p.toFixed(3)}</code>}</p>
        <ReferenceList ids={r.pair} p={p} label={label}/></details>)}
      <h4>{t('按关系消融','Relation ablation')} · {t('祖先模型阈值','Temporal threshold')} {s.temporal_cut.toFixed(2)}</h4>
      <p>{t('Δ 是移除该类入边前后的模型分数差。失去上下文时模型弃权。分数不代表攻击概率。','Δ is the original model score minus the score without that incoming relation. Missing context gives an abstention.')}</p>
      {s.explanations.map((r,i)=><details key={i}><summary>{label(r.target)} · {r.score.toFixed(2)} · {r.kind} ×{r.count} · Δ {r.delta?.toFixed(2)??t('弃权','Abstain')}</summary>
        <ReferenceList ids={[r.target,...r.supporting]} p={p} label={label}/></details>)}
    </section>}
  </section>
}
