import {useEffect, useState} from 'react'
import {ChevronRight, Lock, ShieldCheck, Unlock} from 'lucide-react'
import {call} from './bridge'
import {CaseItem, Translate, codeOf, utc} from './model'
import type {CaseActions} from './Manager'

export const validLogin = (user:string, password:string) =>
  /^[A-Za-z0-9_-]{1,64}$/.test(user) && Array.from(password).length >= 12 && password.length <= 1024

export function Credentials({t, user, password, onUser, onPassword, unlock, repeat, onRepeat}:{
  t:Translate; user:string; password:string; unlock?:boolean; repeat?:string
  onUser:(value:string)=>void; onPassword:(value:string)=>void; onRepeat?:(value:string)=>void
}) {
  return <>
    <label>{t('用户名（字母、数字、- 或 _）','User (letters, digits, - or _)')}
      <input data-action="user" required autoComplete="off" maxLength={64} value={user} onChange={e=>onUser(e.target.value)}/>
    </label>
    <label>{t('案件密码（最少 12 个字符）','Case password (12+ characters)')}
      <input data-action="password" required type="password" maxLength={1024} autoComplete={unlock?'off':'new-password'} value={password} onChange={e=>onPassword(e.target.value)}/>
    </label>
    {onRepeat && <label>{t('确认密码','Repeat password')}
      <input data-action="repeat" type="password" maxLength={1024} required autoComplete="new-password" value={repeat} onChange={e=>onRepeat(e.target.value)}/>
      {repeat && repeat!==password && <small className="warning">{t('密码不一致','Passwords do not match')}</small>}
    </label>}
  </>
}

export function Login({selected,t,managed}:{selected:CaseItem;t:Translate;managed:CaseActions['managed']}) {
  const [user,onUser]=useState(''), [password,onPassword]=useState(''), [repeat,onRepeat]=useState(''), [confirm,confirmId]=useState('')
  const {case_id,locked}=selected
  const valid=validLogin(user,password) && (locked || password===repeat && confirm===case_id)
  return <form className="accessForm" onSubmit={e=>{
    e.preventDefault()
    if (valid) managed(locked?'unlock':'protect',locked?{case_id,user,password}:{case_id,user,password,confirm,snapshot_id:selected.snapshot_id})
    onPassword('');onRepeat('')
  }}>
    {locked?<h2><Lock/> {case_id}</h2>:<>
      <p className="warning">{t('设置首位管理员。核验加密副本后将移除本地工作副本并锁定案件。外部原件、备份与已导出的报告不受影响。请妥善保管密码。',
        'Create the first administrator. The app will verify the encrypted copy, remove the working copy and lock the case. External originals, backups and exported reports are unchanged. Keep your password safe.')}</p>
    </>}
    <Credentials {...{t,user,onUser,password,onPassword,repeat,onRepeat:locked?undefined:onRepeat,unlock:locked}}/>
    {!locked && <label>{t('输入案件 ID 确认加密','Type case ID to confirm encryption')}
      <input data-action="confirm" autoComplete="off" required value={confirm} onChange={e=>confirmId(e.target.value)}/></label>}
    <button className="primary" data-action={locked?'unlock':'protect'} disabled={!valid}>
      {locked?<Unlock/>:<ShieldCheck/>}{locked?t('解锁案件','Unlock case'):t('加密并锁定','Encrypt & lock')}
    </button>
  </form>
}

type Note = {user:string; text:string; at:number; assignee:string; snapshot_id:string; event_id:string}
type Member = {user:string; role:string}

export function Access({selected,t,managed,reopen,eventId,snapshot_id}:{selected:CaseItem;t:Translate;eventId?:string;snapshot_id:string}&CaseActions) {
  const [user,onUser]=useState(''), [password,onPassword]=useState(''), [repeat,onRepeat]=useState(''), [role,choose]=useState('viewer')
  const [members,list]=useState<Member[]>([]), [notes,show]=useState<Note[]>([])
  const [pending,wait]=useState(false), [error,fail]=useState(''), [target,confirm]=useState('')
  const [text,edit]=useState(''), [assignee,assign]=useState(''), [attach,link]=useState(false)
  const {case_id}=selected, admin=selected.role==='admin'
  const access=async(method?:string, extra?:Record<string,unknown>)=>{
    wait(true);fail('')
    try{
      if(method){
        await call(method,{case_id,...extra})
        onUser('');onPassword('');onRepeat('');confirm('')
        if(method==='note'){edit('');assign('');link(false)}
      }
      if(admin)list((await call('members',{case_id})).members)
      show((await call('notes',{case_id})).notes)
    }catch(err){fail(codeOf(err))}finally{wait(false)}
  }
  useEffect(()=>{if(selected.protected)void access()},[selected])
  if(!selected.protected)return <Login {...{selected,t,managed}}/>
  return <>
    <div className="scopeTools"><ShieldCheck size={16}/><b>{selected.user}</b><span className="badge">{selected.role}</span>
      <div className="flex"/><button className="outline" disabled={pending} onClick={()=>managed('lock',{case_id})}><Lock/>{t('锁定','Lock')}</button>
    </div>
    {error&&<p className="warning" role="alert">{error}</p>}
    <p className="muted">{t('在「工作台 → 任务与审批」分派复核任务、管理导出与签署审批。',
      'Visit Workbench → Approvals to assign reviews and manage approval of exports and signatures.')}</p>
    {admin&&<details className="clock"><summary>{t('成员与权限','Members and roles')} · {members.length}</summary>
      <div className="listBox">{members.map(m=><div key={m.user} className="lineItem">
        <span>{m.user} · {m.role}</span>
        {m.user!==selected.user&&<button className="outline danger" disabled={pending} onClick={()=>target===m.user?void access('revoke',{user:m.user}):confirm(m.user)}>
          {target===m.user?t('确认移除','Confirm removal'):t('移除','Remove')}</button>}
      </div>)}</div>
      <form onSubmit={e=>{e.preventDefault();void access('grant',{user,password,role})}}>
        <label>{t('新增成员的角色','New member role')}
          <select value={role} onChange={e=>choose(e.target.value)}>
            <option value="viewer">{t('查看者','Viewer')}</option>
            <option value="analyst">{t('分析员','Analyst')}</option>
            <option value="admin">{t('管理员','Administrator')}</option>
          </select>
        </label>
        <Credentials {...{user,onUser,password,onPassword,repeat,onRepeat,t}}/>
        <button className="outline" data-action="grant" disabled={pending||!validLogin(user,password)||repeat!==password}>{t('添加成员','Add member')}</button>
      </form>
    </details>}
    <h3>{t('案件笔记','Case notes')} · {notes.length}</h3>
    <p className="muted">{t('所有成员可见。请勿填写敏感信息。','Visible to all members. Omit sensitive information.')}</p>
    {selected.role!=='viewer'&&<form onSubmit={e=>{e.preventDefault();void access('note',{text,assignee,snapshot_id,event_id:attach?eventId:undefined})}}>
      <label><textarea data-action="note-text" value={text} onChange={e=>edit(e.target.value)} maxLength={2000} placeholder={t('记录调查结论或待核验事项','Record a finding or question')}/></label>
      <label>{t('指派给成员（可选）','Assign to a user (optional)')}<input autoComplete="off" maxLength={64} value={assignee} onChange={e=>assign(e.target.value)}/></label>
      {eventId&&<label className="tick"><input type="checkbox" checked={attach} onChange={e=>link(e.target.checked)}/>{t('关联选中事件','Attach selected event')}</label>}
      <button className="primary" data-action="note" disabled={!text.trim()||pending}>{t('添加笔记','Add note')}</button>
    </form>}
    <div className="listBox">{notes.map((n,i)=><div className="caseNote" key={i}>
      <small>{n.user} {n.assignee&&' → '+n.assignee} · {utc(n.at*1000).slice(0,19)} UTC</small>
      <p>{n.text}</p>{n.event_id&&<button onClick={()=>reopen(case_id,n.snapshot_id,undefined,n.event_id)}>{t('查看关联事件','Inspect event')}<ChevronRight/></button>}
    </div>)}</div>
  </>
}
