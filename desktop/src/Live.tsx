import {useEffect, useState} from 'react'
import {Radio} from 'lucide-react'
import {call} from './bridge'
import {ImportOptions,Translate,codeOf} from './model'

type Poll = {state:'idle'|'imported'|'rotated'|'partial';snapshot_id:string;offset:number;bytes:number;backlog:number
  added:number;rejected:number;duplicates:number;conflicts:number;watch_id:number;cancelled?:boolean}

export function Live({options,t,close,open}:{options:ImportOptions & {case_id:string;kind:string};t:Translate;close:()=>void;open:()=>void}) {
  const [stats,show]=useState<Poll>()
  const [error,fail]=useState(''), [pending,wait]=useState(false)
  useEffect(()=>{
    let active=true,watch_id:number|undefined,timer:number|undefined
    const release=()=>{if(watch_id!==undefined)void call('unwatch',{watch_id}).catch(()=>{})}
    const poll=async()=>{
      wait(true)
      try{
        const next:Poll=await call('poll',{...options,watch_id})
        if(next.cancelled){if(active)close();return}
        watch_id=next.watch_id
        if(!active){release();return}
        show(prev=>({...next,
          added:next.added+(prev?.added||0),rejected:next.rejected+(prev?.rejected||0),
          conflicts:next.conflicts+(prev?.conflicts||0),duplicates:next.duplicates+(prev?.duplicates||0)}))
        timer=window.setTimeout(poll,5000)
      }catch(err){if(active)fail(codeOf(err))}
      finally{if(active)wait(false)}
    }
    void poll()
    return ()=>{active=false;clearTimeout(timer);release()}
  },[options])
  const status={
    idle:t('等待新记录','Waiting for events'),partial:t('等待完整行','Waiting for line ending'),
    imported:t('已更新快照','Snapshot updated'),rotated:t('日志轮转','Log rotated')}
  return <div className="manager">
    <h3><Radio size={15}/> {options.case_id} · {options.kind}</h3>
    <p className="muted">{t('每 5 秒读取一次新行。关闭即停止，已导入的快照会保留。','Reads new lines every 5 seconds. Close to stop. Imported snapshots are retained.')}</p>
    {error&&<p className="warning">{error}</p>}
    {stats&&<>
      <div className="metrics" data-testid="live">{[
        [stats.added,t('新增','Added')],[stats.rejected,t('拒收','Rejected')],[stats.duplicates,t('重复','Duplicates')],[stats.conflicts,t('冲突','Conflicts')]
      ].map(([value,label])=><div key={label}><strong>{value}</strong><small>{label}</small></div>)}</div>
      <progress className="liveMeter" value={stats.offset} max={stats.bytes || 1}/>
      <div className="trail">{stats.offset.toLocaleString()} / {stats.bytes.toLocaleString()} B · {status[stats.state]}</div>
    </>}
    <div className="actions">
      <button className="outline" onClick={close}>{t('停止','Stop')}</button>
      <button className="primary" data-action="live-open" disabled={!stats?.snapshot_id||pending} onClick={open}>{t('停止并查看最新快照','Stop & open latest')}</button>
    </div>
  </div>
}

type Job = {
  id:number;case_id:string;kind:string;status:'running'|'paused'|'failed';error?:string
  last:{added:number;rejected:number;offset:number;bytes:number;snapshot_id?:string}
}
export function Jobs({t,open}:{t:Translate;open:(case_id:string)=>void}) {
  const [jobs,list]=useState<Job[]>(), [error,fail]=useState(''), [revision,refresh]=useState(0)
  const [pending,wait]=useState(false)
  useEffect(()=>{
    let active=true,timer:number
    const update=async()=>{
      try{
        const result=await call('jobs')
        if(active){list(result.jobs);timer=window.setTimeout(update,2500)}
      }catch(err){if(active)fail(codeOf(err))}
    }
    void update()
    return ()=>{active=false;clearTimeout(timer)}
  },[revision])
  const control=async(id:number,action:string)=>{
    wait(true);fail('')
    try{await call('control',{id,action});refresh(v=>v+1)}
    catch(err){fail(codeOf(err))}
    finally{wait(false)}
  }
  const states={running:t('运行中','Running'),paused:t('已暂停','Paused'),failed:t('跟踪失败','Failed')}
  return <>
    <p className="muted">{t('在“导入数据”中选择现有案件并开启后台跟踪。每 5 秒检查新行。锁定案件或退出应用即停止。打开最新快照查看变化。',
      'Choose an existing case in Import and enable background monitoring. Checks for lines every 5 seconds. Locking the case or exiting stops the job. Open the latest snapshot for changes.')}</p>
    {error&&<p className="warning" role="alert">{error}</p>}
    {jobs&&!jobs.length&&<p className="empty">{t('暂无跟踪任务','No file monitors')}</p>}
    {jobs?.map(({id,kind,case_id,status,error,last})=><div key={id} className="caseNote" data-testid="job">
      <div className="bookends"><strong>#{id} · {case_id} · {kind}</strong><b className={error?'warning':'linked'}>{states[status]} {error}</b></div>
      <small>{t('上次检查','Last check')} · {last.offset} / {last.bytes} B · {last.added} {t('新增','added')} · {last.rejected} {t('拒收','rejected')}</small>
      <div className="scopeTools">
        <button className="outline" disabled={pending} data-action="job-toggle"
          onClick={()=>control(id,status==='running'?'pause':'resume')}>{status==='running'?t('暂停','Pause'):t('继续','Resume')}</button>
        <button className="outline" disabled={pending} data-action="job-stop" onClick={()=>control(id,'stop')}>{t('停止','Stop')}</button>
        <div className="flex"/>
        <button className="outline" disabled={pending||!last.snapshot_id} onClick={()=>open(case_id)}>{t('打开最新快照','Open latest')}</button>
      </div>
    </div>)}
  </>
}
