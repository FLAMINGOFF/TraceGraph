import {useEffect, useState} from 'react'
import {ClipboardCheck, Lock, RefreshCw} from 'lucide-react'
import {call} from './bridge'
import {CaseItem, Run, Translate, codeOf, utc} from './model'
import {Tools} from './Desk'

type Purpose='sign'|'export'|'review'
type Decision='approve'|'deny'
type Task={
  task:string;purpose:Purpose;status:'open'|'approved'|'denied'|'expired'|'used'
  snapshot_id:string;run_id:string;owner:string;assignee:string;expires:number;opened:number
}
type Tasks={items:Task[];required:boolean}
const available=(v:Task)=>v.expires>Date.now()
const expiry=(ms:number)=>utc(ms*1000).slice(0,19)+' UTC'

// Resolve choices at the point of use. The engine checks expiry, identities
// and the pinned snapshot again in the transaction that consumes approval.
export function useApproval(t:Translate,current:CaseItem|undefined,run:string,scope:string,purpose:Purpose){
  const [data,show]=useState<Tasks>(),[task,pick]=useState(''),[pending,wait]=useState(false),[error,fail]=useState('')
  const load=async()=>{
    wait(true);fail('');show(undefined);pick('')
    try{show(await call('tasks',{case_id:current?.case_id}))}
    catch(e){fail(codeOf(e))}finally{wait(false)}
  }
  useEffect(()=>{if(current?.protected)void load()},[current?.case_id,run,scope])
  if(!current?.protected)return {blocked:false,field:null,task:undefined}
  const choices=(data?.items||[]).filter(v=>available(v)&&v.snapshot_id===scope&&v.run_id===run&&
    v.purpose===purpose&&v.status==='approved'&&v.owner===current.user)
  const valid=choices.some(v=>v.task===task)
  const blocked=!data||(data.required&&!valid)
  const field=(pending||!data||data.required)?<div className="v4Approval">
    <p role="status" className={error?'warning':'muted'}>{error||(pending?t('读取审批记录…','Checking approvals…'):
      t('需要对应查询的单次批准。请在「工作台 → 任务与审批」办理。','Single-use approval required. See Workbench → Approvals.'))}</p>
    {data?.required&&choices.length>0&&<label>{t('使用此批准','Use approval')}
      <select value={task} onChange={e=>pick(e.target.value)} data-action={'approval-'+purpose}>
        <option value="">{t('选择审批记录','Choose approval')}</option>
        {choices.map(item=><option key={item.task} value={item.task}>{item.assignee} · {item.task.slice(0,8)} · {expiry(item.expires)}</option>)}
      </select></label>}
    {!pending&&<button type="button" className="outline" onClick={()=>void load()}><RefreshCw/>{t('刷新','Refresh')}</button>}
  </div>:null
  return {blocked,field,refresh:load,task:data?.required&&valid?task:undefined}
}

export function Approvals({current,refCase,t,trace,openRun}:Tools){
  const [data,show]=useState<Tasks>(),[confirmation,confirm]=useState('')
  const [purpose,select]=useState<Purpose>('review'),[assignee,assign]=useState('')
  const [pending,wait]=useState(false),[error,fail]=useState(''),[message,notify]=useState('')
  const {case_id,role,user}=current
  const [inbox,filter]=useState(false),[take,more]=useState(24)
  const [policy,change]=useState(false)
  const incoming=(row:Task)=>row.assignee===user&&row.status==='open'&&available(row)
  const pinned=(row:Task)=>row.snapshot_id===refCase.snapshot_id&&row.run_id===trace.run_id
  const actions={review:t('复核','Review'),sign:t('签名','Sign'),export:t('导出','Export')}
  const states={open:t('待处理','Open'),denied:t('已拒绝','Denied'),approved:t('已批准','Approved'),
    expired:t('已过期','Expired'),used:t('已使用','Used')}
  const refresh=async(method?:'gate'|'request'|'decision',params:Record<string,unknown>={})=>{
    wait(true);fail('');notify('');confirm('');change(false)
    try{
      if(method){
        await call(method,{case_id,...params})
        show(undefined)
        notify(t('更改已保存。','Changes saved.'))
        if(method==='request')assign('')
      }
      show(await call('tasks',{case_id}))
    }catch(e){fail(codeOf(e))}finally{wait(false)}
  }
  const open=async(item:Task)=>{
    wait(true);fail('')
    try{
      const response:{runs:Run[]}=await call('snapshots',{case_id})
      const saved=response.runs.find(row=>row.snapshot_id===item.snapshot_id&&row.run_id===item.run_id)
      if(!saved)throw new Error('RUN_NOT_LISTED')
      openRun(saved)
    }catch(e){fail(codeOf(e))}finally{wait(false)}
  }
  const decide=(v:Task,decision:Decision)=>{
    if(confirmation===v.task+decision)void refresh('decision',{task:v.task,decision})
    else confirm(v.task+decision)
  }
  useEffect(()=>{if(current.protected)void refresh()},[case_id,current.protected])
  if(!current.protected)return <div className="labWelcome"><Lock/>
    <strong>{t('任务与审批仅适用于加密团队案件','Approvals require a protected team case')}</strong>
    <p>{t('打开案件管理启用加密，并添加其他成员。','Enable protection and invite members in Case manager.')}</p>
  </div>
  const items=(data?.items??[]).filter(row=>!inbox||incoming(row)).sort((a,b)=>b.opened-a.opened)
  return <>
    <p className="muted">{t('导出与签名分别授权，均需另一位管理员确认。开启审批后，每项授权在申请后 24 小时内仅可供发起人使用一次。复核任务本身不授予导出权限。',
      'Exports and signatures require separate approvals from another administrator when enabled. Each is valid for the requester once within 24 hours of submission. Review tasks do not grant export rights.')}</p>
    <div className="v4ModelBar inline">
      <button className="outline" disabled={pending} onClick={()=>void refresh()}><RefreshCw/>{t('刷新','Refresh')}</button>
      {data&&<span className="badge" data-testid="policy">{data.required?t('强制审批','Enforced'):t('未强制审批','Optional')}</span>}
      <div className="flex"/>
      {role==='admin'&&data&&<button className="outline" data-action="gate" disabled={pending} onClick={()=>change(!policy)}>
        {data.required?t('关闭强制审批','Disable enforcement'):t('开启强制审批','Require approval')}</button>}
    </div>
    {data&&policy&&<div className="cell">
      <p>{data.required?t('关闭会让所有待处理和已批准任务失效。','Disabling invalidates open and approved tasks.'):
        t('启用后需要另一位管理员批准。仅影响报告导出与签名。','Another administrator will be required. Applies to reports and signing only.')}</p>
      <button className="outline" data-action="confirm-gate" disabled={pending} onClick={()=>void refresh('gate',{required:!data.required})}>
        {t('确认更改','Confirm change')}</button>
    </div>}
    <div role="status">{pending?t('更新中…','Updating…'):message}</div>
    {error&&<p className="warning" role="alert">{error}</p>}
    {data&&role!=='viewer'&&refCase.snapshot_id===current.snapshot_id&&
      <form onSubmit={e=>{e.preventDefault();void refresh('request',{purpose,assignee,run_id:trace.run_id})}}>
        <fieldset className="v4Params" disabled={pending}>
          <label>{t('当前查询的任务','Task for current run')}
            <select value={purpose} data-action="task-purpose" onChange={e=>select(e.target.value as Purpose)}>
              {Object.entries(actions).map(([k,v])=><option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label>{t('受理成员代号','Assignee')}
            <input data-action="task-assignee" autoComplete="off" value={assignee} maxLength={64} required onChange={e=>assign(e.target.value)}/>
          </label>
          <button data-action="task-submit" className="primary" disabled={!assignee.trim()||assignee.toLowerCase()===user?.toLowerCase()}><ClipboardCheck/>{t('提交任务','Request')}</button>
        </fieldset>
      </form>}
    <div className="scopeTools">
      <button className="outline" aria-pressed={!inbox} onClick={()=>filter(false)}>{t('全部记录','All tasks')}</button>
      <button className="outline" aria-pressed={inbox} onClick={()=>filter(true)}>{t('待我处理','Assigned to me')}</button>
      <span className="muted">{items.length}</span>
    </div>
    {data&&items.length===0&&<p className="muted">{t('暂无匹配任务。','No matching tasks.')}</p>}
    {items.slice(0,take).map(v=><div className="v4Task" data-testid="task" key={v.task}>
      <div className="inline">
        <strong>{actions[v.purpose]}</strong><span>{v.owner} → {v.assignee}</span><div className="flex"/>
        <span className="badge">{!available(v)&&['approved','open'].includes(v.status)?states.expired:states[v.status]}</span>
      </div>
      <p>{t('任务','Task')} {v.task.slice(0,8)} · {t('截止','Expires')} {expiry(v.expires)}</p>
      <div className="inline">
        <code>{t('查询','Run')} {v.run_id.slice(0,10)} · {v.snapshot_id.slice(0,10)}</code>
        <div className="flex"/>
        {!pinned(v)?<button type="button" className="outline" disabled={pending} onClick={()=>void open(v)}>{t('打开查询','Open run')}</button>:
          incoming(v)&&role!=='viewer'&&v.snapshot_id===current.snapshot_id?
          (['deny','approve'] as Decision[]).map(k=><button type="button" className="outline" key={k} data-action={'task-'+k} disabled={pending}
            onClick={()=>decide(v,k)}>{confirmation===v.task+k?t('确认','Confirm '):''}{k==='approve'?t('批准','Approve'):t('拒绝','Deny')}</button>):
          <small>{t('当前查询','Current run')}</small>}
      </div>
    </div>)}
    {items.length>take&&<button className="outline" onClick={()=>more(take+24)}>{t('更多','More')}</button>}
  </>
}
