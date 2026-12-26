import {useEffect,useState} from 'react'
import {RefreshCw, ShieldCheck} from 'lucide-react'
import {Metrics,ReferenceList,Status,Tools,labels,pinned,useRequest} from './Desk'

type Assessment={
  defined:boolean;minimal_sets:string[][];limited:boolean;events:number;sources:number;families:number;duplicates:number;shared:number;unknown:number
  robust:number;interval:[number,number];strict:number;target:string;samples:number
  paths:{refs:string[];candidates:number;uncertain:number;families:string[];support:number}[]
  critical:{family:string;events:number;impact:number;refs:string[]}[]
  minimum:string[];confounders:string[];note:string
}
const pct=(x:number)=>(x*100).toFixed(1)+'%'

export function Reliability(p:Tools){
  const {t}=p, label=labels(p)
  const [prior,setPrior]=useState(50),[loss,setLoss]=useState(5),[samples,setSamples]=useState(1024)
  const req=useRequest<{limited:boolean;reliability:Assessment}>()
  const data=req.data?.reliability
  const [applied,apply]=useState('')
  const options={prior:prior/100,loss:loss/100,samples}
  const run=async()=>{
    if(await req.run('insight',{...pinned(p),section:'reliability',language:t('zh','en'),masked:p.masked,...options}))
      apply(JSON.stringify(options))
  }
  useEffect(()=>{void run()},[])
  const aliases=new Map<string,number>()
  const familyName=(family:string)=>{
    if(!aliases.has(family))aliases.set(family,aliases.size+1)
    return p.masked?t('来源组 ','Family ')+aliases.get(family):family
  }
  return <>
    <p className="muted">{t('将同一传感器衍生的来源分组，检查证据链对来源缺失的敏感性。数值估计路径在假设下仍可用的比例，不能用于判断攻击发生概率。',
      'Group dependent sources and test sensitivity to missing evidence. Percentages model path availability under assumptions. They cannot establish the probability of an attack.')}</p>
    <fieldset className="v6Params" disabled={req.pending}>
      <label>{t('先验','Prior')} <b>{prior}%</b><input aria-label={t('先验','Prior')} type="range" min={1} max={99} value={prior} onChange={e=>setPrior(+e.target.value)}/></label>
      <label>{t('缺失率','Loss')} <b>{loss}%</b><input data-action="loss" aria-label={t('缺失率','Loss')} type="range" min={0} max={50} value={loss} onChange={e=>setLoss(+e.target.value)}/></label>
      <label>{t('抽样次数','Samples')} <select value={samples} onChange={e=>setSamples(+e.target.value)}>{[512,1024,2048,4096].map(n=><option key={n}>{n}</option>)}</select></label>
      <button data-action="assess" className="outline" onClick={run}><RefreshCw/>{t('重新估计','Recompute')}</button>
    </fieldset>
    <Status {...req}/>
    {data&&<div data-testid="reliability">
      {applied!==JSON.stringify(options)&&<p className="warning">{t('显示上次结果，新参数尚未应用。','Showing previous estimate. Apply the new settings to update.')}</p>}
      {(data.limited||req.data?.limited)&&<p className="warning">{t('限定范围内的部分结果','Partial coverage within this run')}</p>}
      <div className="v6Estimate">
        <div><ShieldCheck size={18}/>{t('路径可用性','Path availability')}<strong>{data.defined?pct(data.robust):'—'}</strong>
          <small>{t('区间','Interval')} {data.defined?data.interval.map(pct).join(' – '):'—'}</small></div>
        <div><b>{label(data.target)}</b><small>{t('严格路径','Strict')} {data.defined?pct(data.strict):'—'} · {data.samples} {t('次抽样','draws')}</small>
          <p className="muted">{data.note}</p></div>
      </div>
      <Metrics values={[[t('来源','Sources'),data.sources],[t('来源组','Families'),data.families],
        [t('重复记录','Duplicates'),data.duplicates],[t('共享','Shared'),data.shared],[t('未知','Unknown'),data.unknown]]}/>
      <div className="v6EvidenceGrid">
        <div>
          <h3>{t('逐条结论 · 证据路径','Conclusions · paths')} <span className="count">{data.paths.length}</span></h3>
          {data.paths.map((path,i)=><div className="v6Finding" key={i}>
            <div><b>#{i+1}</b> · {t('支持度','Support')} <strong>{pct(path.support)}</strong></div>
            <small>{path.families.map(familyName).join(' · ')}</small>
            <p>{t('候选边','Candidates')} {path.candidates} · {t('待核','Uncertain')} {path.uncertain}</p>
            <ReferenceList ids={path.refs} {...{label,p}}/>
          </div>)}
          {!data.paths.length&&<p className="muted">{t('当前范围内未形成路径','No path in scope')}</p>}
        </div>
        <div>
          <h3>{t('移除单个来源组的影响','Impact of removing one family')}</h3>
          {data.critical.map((item,i)=><div className="v6Finding" key={i}>
            <div><b>{familyName(item.family)}</b> · {item.events} {t('条','events')} <strong>{pct(item.impact)}</strong></div>
            <meter min={0} max={1} value={Math.max(0,item.impact)} aria-label={familyName(item.family)}/>
            <ReferenceList ids={item.refs} {...{label,p}}/>
          </div>)}
          <h3>{t('最小集合','Minimum set')}</h3>
          {data.minimal_sets.map((set,i)=><p key={i}>{set.map(familyName).join(' · ')}</p>)}
          {data.confounders.map((v,i)=><p className="warning" key={i}>{v}</p>)}
        </div>
      </div>
    </div>}
  </>
}
