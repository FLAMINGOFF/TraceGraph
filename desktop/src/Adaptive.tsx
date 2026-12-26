import {useEffect,useState} from 'react'
import {Activity,ChevronRight,Layers3,RotateCcw} from 'lucide-react'
import {Status,Tools,labels,pinned,useRequest} from './Desk'
import {time} from './model'

type Rank={event_id:string;score:number}
type History=Rank&{history:number;level:'actor'|'host';support:number}
type Count={scored:number;abstained:number}
type Learned=Count&{flagged:number;threshold:number;ranked:Rank[]}
type Data={
  events:number;truncated:boolean
  models:Learned[]
  adaptive:Count&{hosts:number;actors:number;drift:number|null;ood:number;ranked:History[]}
  online_sage?:Count&{novel:number;excess:number;ranked:Rank[]}
  structural:Learned
  candidate_v6?:Learned&{channel:string}
  dynamic_v6?:Learned
}
type Mode='online_sage'|'adaptive'|'structural'|'legacy'|'candidate_v6'|'dynamic_v6'

export function Adaptive(p:Tools){
  const {t}=p,describe=labels(p)
  const request=useRequest<Data>(),d=request.data
  const [mode,set]=useState<Mode>('adaptive'),[only,filter]=useState(false)
  const refresh=()=>request.run('models',{...pinned(p),algorithm:'sage4'})
  useEffect(()=>{void refresh()},[])
  const byID=new Map(p.trace.events.map(e=>[e.id,e]))
  const modes=[
    ['adaptive',Activity,t('自适应行为图','Adaptive behaviour graph'),d?.adaptive],
    ['online_sage',Activity,t('在线 GraphSAGE','Online GraphSAGE'),d?.online_sage],
    ['structural',Layers3,t('结构模型 v5','Structural v5'),d?.structural],
    ['legacy',Layers3,'GraphSAGE v4',d?.models[0]],
    ['candidate_v6',Layers3,t('回溯模型 v6','Retrospective v6'),d?.candidate_v6],
    ['dynamic_v6',Activity,t('动态 Transformer','Dynamic Transformer'),d?.dynamic_v6],
  ] as const
  const selected=modes.find(([key])=>mode===key)!
  const model=selected[3]
  const learned=mode==='structural'?d?.structural:mode==='legacy'?d?.models[0]:
    mode==='candidate_v6'?d?.candidate_v6:mode==='dynamic_v6'?d?.dynamic_v6:null
  const stats=d?.adaptive
  const ranks=model?.ranked.filter(r=>!only||('support' in r?r.support===0:r.score>(learned?.threshold??100)))??[]
  return <>
    <p className="muted">{t('行为图先用同一主机更早的活动评分，再更新基线。结构模型使用合成样本。各项分数独立解读，不能据此认定攻击。',
      'The behaviour graph scores observations before updating the host baseline. Structural models use synthetic training. Each score is independent and cannot establish an incident.')}</p>
    <div className="v4Loading" aria-live="polite">
      <Status {...request}/>{request.pending&&<span>{t('正在本机拟合基线…','Fitting local baselines…')}</span>}
      {request.error&&<button className="outline" onClick={refresh}><RotateCcw/>{t('重试','Retry')}</button>}
      {d?.truncated&&<span className="warning">{t('当前图已截断，结果只覆盖可见记录。','Truncated graph. Only visible observations were analysed.')}</span>}
    </div>
    {stats&&d&&model&&<div data-testid="adaptive">
      <div className="v5Band v5Numbers">
        {[[t('主机','Hosts'),stats.hosts],[t('主体','Actors'),stats.actors],
          [t('已评记录中的新动作','Scored novel actions'),stats.ood],
          [t('分布漂移 · JS','Drift · JS'),stats.drift==null?'—':stats.drift.toFixed(3)],
        ].map(([k,v])=><div key={k}><small>{k}</small><strong>{v}</strong></div>)}
      </div>
      <p className="muted">{t('漂移比较每台主机在窗口前后的动作分布，范围为 0 到 1。横线表示缺少可比较的历史。',
        'Drift compares earlier and later action distributions by host on a 0–1 scale. A dash marks insufficient history.')}</p>
      <div className="v5Modes" style={{gridTemplateColumns:'repeat(auto-fit,minmax(min(100%, 220px),1fr))'}}>
        {modes.map(([key,Icon,title,m])=>m&&<button className="v5Mode" key={key}
          aria-pressed={mode===key} data-action={'baseline-'+key} onClick={()=>{set(key);filter(false)}}>
          <span><Icon/>{title}</span>
          <strong>{(100*m.scored/Math.max(1,d.events)).toFixed(1)}% <small>{t('可评分','scorable')}</small></strong>
          <span className="v5Rail"><span style={{width:100*m.scored/Math.max(1,d.events)+'%'}}/></span>
          <small>{t('已评','Scored')} {m.scored} / {d.events}　·　{t('弃权','Abstained')} {m.abstained}</small>
        </button>)}
      </div>
      {mode==='candidate_v6'&&<p className="muted">{t(
        '回溯时可使用前后文。时间顺序不会生成证据边。当前分支',
        'Retrospective analysis can use later observations. Time order never creates evidence edges. Selected branch'
      )} · {d.candidate_v6?.channel}</p>}
      {mode==='dynamic_v6'&&<p className="muted">{t(
        '仅沿已知入边使用更早的观测。没有可用历史时弃权。',
        'The forecast follows incoming edges to earlier observations only. Missing history results in abstention.'
      )}</p>}
      <div className="inline v5Heading">
        <h3>{selected[2]} · {t('复核排序','Ranking')}</h3><div className="flex"/>
        {mode!=='online_sage'&&<label className="tick"><input type="checkbox" data-action="baseline-filter" checked={only} onChange={e=>filter(e.target.checked)}/>
          {learned?t('仅显示高于阈值的记录','Above threshold only'):t('仅显示新动作','Novel actions only')}</label>}
      </div>
      <p className="v5Summary">{mode==='online_sage'&&d.online_sage?
        t('同一时间组内先预测再训练。首次出现的类别有 '+d.online_sage.novel+' 条，保留为未知。学习至少八个历史目标并观察两种类别后才开始评分。',
          'Score each time group before updating the model. '+d.online_sage.novel+' unseen actions remain unknown. Scoring needs eight prior training examples and two categories.'):learned?
        t('合成阈值 '+learned.threshold.toFixed(2)+'，共有 '+learned.flagged+' 条记录超出。只用于模型比较。',
          learned.flagged+' scores above the synthetic threshold of '+learned.threshold.toFixed(2)+'. For comparison only.'):
        t('历史列为同主机相同动作次数与此前观测总数。新颖度用于排序，没有自动告警阈值。',
          'History shows earlier matching actions over earlier observations on that host. Novelty ranks the list without an alert threshold.')}</p>
      {mode==='online_sage'&&!!d.online_sage?.excess&&<p className="warning">
        {t('历史动作类别超过 32 类，跳过观测数','Skipped observations with more than 32 historical classes')} · {d.online_sage.excess}
      </p>}
      {!!ranks.length&&<div className="v5Rank v5RankHead">
        <span>{t('观测','Observation')}</span><span>UTC</span>
        <span>{mode==='online_sage'?'':learned?t('判断','Result'):t('依据','Basis')}</span><span>{mode!=='adaptive'?'':t('历史','History')}</span>
        <span>{learned?t('得分','Score'):t('新颖度','Novelty')}</span>
      </div>}
      {ranks.map(r=>{
        const event=byID.get(r.event_id)
        const h='support' in r?r as History:undefined
        const hot=learned?r.score>learned.threshold:h?.support===0
        return <button key={r.event_id} className="v5Rank" onClick={()=>p.inspect(r.event_id)}>
          <span>{describe(r.event_id)}</span>
          <code>{event?time(event.t):'—'}</code>
          <span>{mode==='online_sage'?'':h?(h.level==='actor'?t('主体','Actor'):t('主机','Host')):hot?t('超出','Above'):t('未超出','Within')}</span>
          <code>{h?h.support+' / '+h.history:''}</code>
          <div className={'v5Rail'+(hot?' hot':'')}><div style={{width:Math.max(0,Math.min(r.score,100))+'%'}}/></div>
          <code className={hot?'warning':''}>{r.score.toFixed(2)}</code>
          <ChevronRight/>
        </button>
      })}
      {!ranks.length&&<p className="muted">{only?t('当前列表没有符合筛选的记录。','No displayed scores match this filter.'):
        t('上下文不足，当前查询没有可排序的记录。','Not enough context to rank records in this query.')}</p>}
      {model.scored>model.ranked.length&&<p className="muted">{t('仅展示并筛选前 '+model.ranked.length+' 条。','Filtering applies to the top '+model.ranked.length+' scores only.')}</p>}
    </div>}
  </>
}
