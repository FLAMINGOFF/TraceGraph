import {useEffect, useState} from 'react'
import {CheckCircle2, ChevronRight, Download, Lock, Play, Scale} from 'lucide-react'
import {Metrics,Tools,labels,Status,useRequest} from './Desk'
import {abbreviated,opInfo,utc} from './model'

type Value = number|null
type Params = {algorithm:string;seed:number;percentile:number;corruption?:number}
type CI = [number,number]|null
type Evaluation = {
  confidence:{f1:CI;recall:CI;precision:CI;coverage:CI;repetitions:number}
  id:string; name:string; seed:number; percentile:number; version:string; dataset:string; threshold:number
  corruption:number; split:{train:number;calibration:number;holdout:number}
  graphs:number; nodes:number; pooled:{unscored_positive:number;unscored_negative:number;tp:number;fp:number;tn:number;fn:number;precision:Value;recall:Value;f1:Value;false_positive_rate:Value;coverage:Value}
  roc:[number,number][]; pr:[number,number][]; roc_auc:Value; average_precision:Value
  ablation:{name:string;f1:Value}[]; drift:{js:Value};fit_ms:number;p95_ms:number
}
type Entry={data:Evaluation,params:Params}
const fmt=(v:Value,n=4)=>v==null||!Number.isFinite(v)?'—':v.toFixed(n)
const noiseAware=(id:string)=>['sage','sage4','ensemble'].includes(id)
const interval=(x:CI)=>x?x.map(v=>fmt(v,3)).join(' – '):'—'
const summary=({data:d}:Entry)=>({
  id:d.id,graphs:d.graphs,nodes:d.nodes,seed:d.seed,percentile:d.percentile,corruption:d.corruption,threshold:d.threshold,
  pooled:d.pooled,roc:d.roc,pr:d.pr,roc_auc:d.roc_auc,average_precision:d.average_precision,confidence:d.confidence,
  scheduled:d.ablation.find(r=>r.name==='drop-20pct-edges')?.f1,random:d.ablation.find(r=>r.name==='random-20pct-edges')?.f1,
})
const methods = [
  ['sage4','GraphSAGE v4'],['rgcn','R-GCN'],['hgt','HGT'],['tgn','TGN'],
  ['contrastive','Contrastive'],['graphmae','GraphMAE'],['ensemble','Ensemble'],
  ['sage','GraphSAGE v3'],['gat','GAT'],['temporal','Temporal GNN'],['autoencoder','Graph Autoencoder'],
  ['forest','Isolation Forest'],['transformer','Graph Transformer'],
]
function Plot({data,name,x,y,score,baseline=false}:{
  data:[number,number][];name:string;x:string;y:string;score:string;baseline?:boolean
}){
  const points=data.filter(([x,y])=>Number.isFinite(x)&&Number.isFinite(y))
  const [index,set]=useState<number>()
  const hit=index==null?undefined:points[index]
  const alt=hit?name+' · '+x+' '+fmt(hit[0],3)+' · '+y+' '+fmt(hit[1],3):name+' · '+score
  return <div className="plot">
    <div className="inline"><strong>{name}</strong><div className="flex"/><code>{score}</code></div>
    <svg viewBox="0 0 300 192" role="img" tabIndex={0} aria-label={alt}
      onBlur={()=>set(undefined)} onFocus={()=>set(old=>old??0)}
      onMouseLeave={e=>{if(document.activeElement!==e.currentTarget)set(undefined)}}
      onKeyDown={e=>{
        if(!points.length)return
        const i=index??0
        const next=e.key==='Home'?0:e.key==='End'?points.length-1:e.key==='ArrowLeft'?i-1:e.key==='ArrowRight'?i+1:null
        if(next===null)return
        e.preventDefault()
        set(Math.max(0,Math.min(next,points.length-1)))
      }}
      onMouseMove={e=>{
        const b=e.currentTarget.getBoundingClientRect()
        const x=((e.clientX-b.left)*300/b.width-40)/246
        const y=1-((e.clientY-b.top)*192/b.height-11)/143
        const distance=(i:number)=>Math.hypot(points[i][0]-x,points[i][1]-y)
        if(points.length)set(points.reduce((best,_,i)=>distance(i)<distance(best)?i:best,0))
      }}>
      <g transform="translate(40 11)">
        {[0,.25,.5,.75,1].map(v=><g key={v}>
          <path stroke="var(--outline)" strokeWidth=".55" fill="none" d={`M0 `+v*143+'h246 M'+v*246+' 0v143'}/>
          <text x={v*246} y={159} textAnchor="middle">{v}</text>
          <text x={-6} y={(1-v)*143+3} textAnchor="end">{v}</text>
        </g>)}
        {baseline&&<path d="M0 143L246 0" stroke="var(--subtle)" strokeDasharray="3 4"/>}
        {points.length>0&&<polyline stroke={baseline?'var(--accent)':'var(--blue)'} strokeLinejoin="round" strokeWidth="2.3" fill="none"
          points={points.map(([a,b])=>[a*246,(1-b)*143].join(',')).join(' ')}/>}
        {hit&&<circle cx={hit[0]*246} cy={(1-hit[1])*143} r="4" fill="var(--text)" stroke="var(--bg)"/>}
        <text x={123} y={175} textAnchor="middle">{x}{hit?' '+fmt(hit[0],3):''}</text>
        <text transform="translate(-30 72) rotate(-90)" textAnchor="middle">{y}{hit?' '+fmt(hit[1],3):''}</text>
      </g>
    </svg>
    <div role="status" className="visuallyHidden">{hit?alt:''}</div>
  </div>
}
export function Lab({t}:Tools){
  const req=useRequest<Evaluation>(),file=useRequest<{folder:string,digest:string}>()
  const report=useRequest<{ok:boolean}>()
  const [algorithm,choose]=useState('sage4'),[seed,set]=useState('9216'),[pct,percentile]=useState('95')
  const [noise,vary]=useState('30')
  const [entries,save]=useState<Entry[]>([]), [at,select]=useState(0)
  const [showRecords,records]=useState(false)
  const current=entries[at]
  const d=current?.data,m=d?.pooled
  const busy=req.pending||file.pending||report.pending
  const run=async()=>{
    const params:Params={algorithm,seed:Number(seed),percentile:Number(pct)}
    if(noiseAware(algorithm))params.corruption=Number(noise)
    file.clear();report.clear()
    const data=await req.run("lab",params)
    if(data){
      save(old=>[{data,params},...old].slice(0,16));select(0)
      records(false)
    }
  }
  return <>
    <p className="muted">{t('用相同的合成留出集比较模型。校准分位决定复核阈值。单次分数无法衡量真实案件的检出率。',
      'Compare runs on the same synthetic holdout. The calibration percentile sets the flagging threshold. These scores do not measure real incident detection.')}</p>
    <form className="inline labForm" onSubmit={e=>{e.preventDefault();void run()}}>
      <label>{t('算法','Model')}<select data-action="lab-method" value={algorithm} onChange={e=>choose(e.target.value)}>
        {methods.map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label>
      <label>{t('训练种子','Training seed')}<input type="number" step={1} min={0} max={2147483647} required value={seed} onChange={e=>set(e.target.value)}/></label>
      <label>{t('校准分位','Percentile')}<input type="number" min={80} max={99} required value={pct} onChange={e=>percentile(e.target.value)}/></label>
      {noiseAware(algorithm)&&<label>{t('训练扰动 %','Noise %')}<input type="number" min={0} max={75} required value={noise} onChange={e=>vary(e.target.value)}/></label>}
      <button className="primary" disabled={busy} data-action="lab-run"><Play/>{t('运行','Run')}</button>
      <button className="outline" type="button" disabled={!current||busy} title={t('用已选运行参数重新计算，导出结果','Recompute and export the selected run')}
        data-action="lab-export" onClick={()=>{file.clear();void file.run('lab_export',current.params)}}><Download/>{t('导出','Export')}</button>
    </form>
    <Status {...req}/><Status {...file}/>
    {file.data&&<div className="receipt" data-testid="lab-file">{file.data.folder} · <code>{file.data.digest}</code></div>}
    {!d&&!busy&&<div className="labWelcome">
      <Scale/><strong>{t('选择模型，运行可复现实验','Select a model to benchmark')}</strong>
      <p>{t('完成后可查看 ROC 和 PR 曲线、混淆矩阵、消融实验与漂移，并导出结果。','Inspect ROC and PR curves, confusion matrix, ablations and drift, then export the results.')}</p>
    </div>}
    {entries.length>0&&<div className="v4Paper">
      <p className="muted">{t('报告汇总本次工作台内所有合成实验。内容仅含参数、指标与曲线，HTML 文件未签名。','Include all synthetic runs from this workbench in an unsigned HTML report with parameters, metrics and curves.')}</p>
      <button className="outline" data-action="paper" disabled={busy} onClick={()=>{
        report.clear()
        void report.run('save_study',{language:t('zh','en'),runs:entries.map(summary)})
      }}><Download/>{t('交互研究报告','Interactive report')} · {entries.length}</button>
    </div>}
    <Status {...report}/>
    {report.data?.ok&&<p role="status" className="linked" data-testid="paper-file">{t('已保存。用本机浏览器打开，选择模型查看曲线或切换混淆矩阵。','Saved. Open locally and select a model to examine curves or toggle confusion matrices.')}</p>}
    {d&&m&&<div data-testid="lab-results">
      <div className="scopeTools">
        <button type="button" className="outline" aria-pressed={!showRecords} onClick={()=>records(false)}>{d.name} · {d.percentile}th</button>
        <button type="button" data-action="lab-history" className="outline" aria-pressed={showRecords} onClick={()=>records(true)}>{t('本次基准对比','Benchmark runs')} · {entries.length}</button>
        <div className="flex"/><small className="muted">{d.graphs} {t('张图','graphs')} · {d.nodes} {t('个节点','nodes')} · {d.version}</small>
      </div>
      {showRecords?<div className="recordTable">
        <p className="muted">{t('工作台关闭前保留最近 16 次运行。选择一行查看详情。','Select a row for details. Up to 16 runs are kept until close.')}</p>
        <div className="lineItem"><span>{t('模型','Model')}</span><span>{t('种子','Seed')}</span><span>{t('分位','Rank')}</span><span>F1</span><span>AUC</span><span>P95 ms</span></div>
        {entries.map(({data:r},i)=><button className="lineItem" aria-pressed={i===at} key={i} onClick={()=>{select(i);records(false);file.clear()}}>
          <span>{r.name}{noiseAware(r.id)?' · '+r.corruption+'%':''}</span><code>{r.seed}</code><code>{r.percentile}</code><code>{fmt(r.pooled.f1)}</code>
          <code>{fmt(r.roc_auc)}</code><code>{fmt(r.p95_ms,2)}</code>
        </button>)}
      </div>:<>
        <Metrics values={[[t('精确率','Precision'),fmt(m.precision)],[t('召回率','Recall'),fmt(m.recall)],['F1',fmt(m.f1)],
          [t('误报率','FPR'),fmt(m.false_positive_rate)],[t('覆盖率','Coverage'),fmt(m.coverage)]]}/>
        {d.confidence&&<div className="v4CI" data-testid="confidence">
          <b>{t('95% 区间，按图重采样','95% graph bootstrap')} × {d.confidence.repetitions}</b>
          <span>F1　{interval(d.confidence.f1)}</span>
          <span>{t('精确率','Precision')}　{interval(d.confidence.precision)}</span>
          <span>{t('召回率','Recall')}　{interval(d.confidence.recall)}</span>
        </div>}
        <div className="twinPlots">
          <Plot data={d.roc} name="ROC" x="FPR" y="TPR" score={'AUC '+fmt(d.roc_auc)} baseline/>
          <Plot data={d.pr} name="PR" x="Recall" y="Precision" score={'AP '+fmt(d.average_precision)}/>
        </div>
        <div className="twinPlots">
          <div><h3>{t('混淆矩阵','Confusion matrix')}</h3>
            <div className="matrix">{[['TP',m.tp],['FN',m.fn],['FP',m.fp],['TN',m.tn]].map(([k,v])=>
              <span key={k}><small>{k}</small><b>{v}</b></span>)}</div>
            {(m.unscored_positive+m.unscored_negative)>0&&<small className="muted">{t('未评分样本','Unscored')} · +{m.unscored_positive} / −{m.unscored_negative}</small>}
          </div>
          <div><h3>{t('消融实验 · F1','Ablation · F1')}</h3>
            {d.ablation.map((a,i)=><div key={i} className="inline miniBar">
              <span>{a.name}</span><i><b style={{width:100*(a.f1||0)+'%'}}/></i><code>{fmt(a.f1)}</code></div>)}
          </div>
        </div>
        <Metrics values={[[t('漂移 · JS','Drift · JS'),fmt(d.drift.js)], [t('阈值','Threshold'),fmt(d.threshold,2)],
          [t('训练 ms','Fit ms'),fmt(d.fit_ms,1)],['P95 ms',fmt(d.p95_ms,2)]]}/>
        <p className="muted">{t('训练 / 校准 / 留出图','Train / calibration / test graphs')} · {d.split.train} / {d.split.calibration} / {d.split.holdout}
          {noiseAware(d.id)&&<> · {t('训练扰动','Training noise')} {d.corruption}%</>}</p>
        <p className="muted">{d.dataset} · {t('种子','Seed')} {d.seed} · {t('未定义的值显示为 —','Undefined values appear as —')}</p>
      </>}
    </div>}
  </>
}

type Decision='normal'|'anomaly'|'unknown'
type Outcome={own:null|{vote:Decision;reason:string};status:'pending'|'waiting'|'agreed'|'unresolved';label:null|boolean;votes:number}

export function Review(p:Tools){
  const {trace,current,t,masked,view,refCase,active}=p
  const request=useRequest<Outcome>(),d=request.data
  const [id,pick]=useState(trace.events.find(v=>v.id===active.id)?.id??trace.events[0]?.id)
  const [decision,vote]=useState<Decision>('unknown'), [reason,why]=useState(''), [confirm,commit]=useState(false)
  const selected=trace.events.find(e=>e.id===id), label=labels(p)
  const row=selected&&view(selected)
  useEffect(()=>{
    request.clear();vote('unknown');why('');commit(false)
    if(current.protected&&id)void request.run('review',{...refCase,event_id:id})
  },[refCase,id,current.protected])
  const status={
    pending:t('待审阅','Awaiting review'), waiting:t('等待另一名成员','Waiting for second reviewer'),
    agreed:t('两人一致','Agreement'), unresolved:t('保留未知','Unresolved'),
  }
  const votes={normal:t('正常','Normal'),anomaly:t('异常','Anomaly'),unknown:t('证据不足','Insufficient evidence')}
  if(!current.protected)return <div className="labWelcome">
    <Lock/><strong>{t('独立标注需要加密团队案件','Review requires a protected team case')}</strong>
    <p>{t('在案件管理中启用保护并添加另一名分析员。两人分别登录，对相同快照的事件独立标注。未达成一致的事件保持未知。',
      'Protect a case, then add another analyst. Each member signs in separately to review the same snapshot. Disagreements remain unknown.')}</p>
  </div>
  const send=async()=>{
    const r=await request.run('annotate',{...refCase,event_id:id,vote:decision,reason})
    if(r){why('');commit(false)}
  }
  return <>
    <p className="muted">{t('标注前独立查阅证据。此视图不显示模型分数或其他人的理由。如需严格盲评，请另用独立抽样任务。',
      'Assess evidence independently. Scores and other reviewers’ reasons are hidden here. For blinded studies, use separately sampled assignments.')}</p>
    <div className="duo">
      <div>
        <h3>{t('查询内的事件','Events in query')} · {trace.events.length}</h3>
        <div className="ledger">{trace.events.map((e,i)=><button className="lineItem" disabled={request.pending}
          key={i} aria-pressed={e.id===id} onClick={()=>pick(e.id)}>
          <span>{label(e.id)}<small>{opInfo(e.op,t).label} · {utc(e.t)}</small></span><ChevronRight/>
        </button>)}</div>
      </div>
      <div>
        {row&&<button className="cite" onClick={()=>p.inspect(id)}>{t('打开证据','Open evidence')} · {abbreviated(row.origin_id)}<ChevronRight/></button>}
        <Status {...request}/>
        {d&&<div data-testid="review-state">
          <h4>{status[d.status]} · {d.votes} / 2</h4>
          {d.label!=null&&<p className="linked">{d.label?votes.anomaly:votes.normal}</p>}
          {d.own?<div className="receipt"><CheckCircle2 size={14}/> {t('我的标注','My review')} · {votes[d.own.vote]}
            <p>{masked?t('理由已遮盖','Reason masked'):d.own.reason}</p>
          </div>:current.role==='viewer'?<p className="muted">{t('需要分析员或管理员权限。','Analyst or administrator required.')}</p>
            :d.votes<2&&<form onSubmit={e=>{e.preventDefault();if(confirm&&!request.pending)void send()}}>
              <label>{t('判断','Decision')}<select value={decision} data-action="decision" disabled={request.pending}
                onChange={e=>{vote(e.target.value as Decision);commit(false)}}>
                {Object.entries(votes).map(([key,value])=><option key={key} value={key}>{value}</option>)}
              </select></label>
              <label>{t('理由（不要包含敏感信息）','Reason without sensitive data')}<textarea required data-action="reason"
                value={reason} disabled={request.pending} maxLength={300} rows={4} onChange={e=>{why(e.target.value);commit(false)}}/></label>
              <label className="tick"><input type="checkbox" checked={confirm} data-action="confirm-review"
                onChange={e=>commit(e.target.checked)}/>{t('提交后无法修改','My review will be final')}</label>
              <button className="primary" disabled={!confirm||!reason.trim()||request.pending} data-action="annotate">{t('提交标注','Submit review')}</button>
            </form>}
        </div>}
      </div>
    </div>
  </>
}
