import { useEffect, useState } from 'react'
import { Archive, ArrowRight, Radio, Check, ChevronRight, CircleCheck, FileDiff, Folder, History, Loader2, Lock, RotateCcw, ShieldCheck, Trash2, Unlock } from 'lucide-react'
import { Jobs } from './Live'
import { Access } from './Access'
import { call } from './bridge'
import { CaseItem, CaseRef, EventRow, Run, Snapshot, Translate, codeOf, opInfo, utc } from './model'

type HistoryData = { snapshots: Snapshot[]; runs: Run[] }
type Diff = { added: number; removed: number; changed: number; added_edges: number; removed_edges: number
  samples: { change: string; event: EventRow }[] }
type Verification = { verified:boolean; snapshots:number; sources:number; runs:number; head:string }
type Audit = { verified: boolean; entries: { at: number; action: string; detail?: string; snapshot_id: string; run_id?: string; digest: string }[] }
type Tab = 'cases' | 'history' | 'audit' | 'secure' | 'access' | 'jobs'
type Operation = 'seal' | 'restore' | 'remove' | 'lock' | 'unlock' | 'protect' | 'watch'

export type CaseActions = {
  reopen: (name?: string, sid?: string, run?: Run, seed?: string) => void
  managed: (method: Operation, params: Record<string, unknown>) => void
}

export function Manager({ t, current, cases, demo, reopen, managed, eventId }: CaseActions & {
  t: Translate; current?: CaseRef; eventId?:string; cases: CaseItem[]; demo: () => void
}) {
  const [tab, switchTo] = useState<Tab>('cases')
  const [history, list] = useState<HistoryData>()
  const [audit, review] = useState<Audit>()
  const [verification, verified] = useState<Verification>()
  const [custodian, assign] = useState('')
  const [checking, check] = useState(false)
  const [error, fail] = useState('')
  const [compare, against] = useState('')
  const [diff, changes] = useState<Diff>()
  const [method, action] = useState<Operation>('seal')
  const [password, secret] = useState('')
  const [repeat, repeatSecret] = useState('')
  const [name, identify] = useState('')
  const [pending, wait] = useState(false)
  const selected = cases.find(c => c.case_id === current?.case_id)
  const viewer = selected?.role==='viewer'
  const historical = !!selected && selected.snapshot_id !== current?.snapshot_id
  const demoActive = current?.case_id === 'Demo-01'
  const wrongId = name.toLowerCase() === 'demo-01' || !/^[A-Za-z0-9_-]{1,64}$/.test(name) || cases.some(c => c.case_id.toLowerCase() === name.toLowerCase())
  const disabled = method === 'remove' ? !selected || historical || name !== current?.case_id || demoActive
    : Array.from(password).length < 12 || (method === 'seal' ? password !== repeat || !selected || historical || demoActive : wrongId)
  const clear = () => { secret(''); repeatSecret(''); identify(''); fail('') }

  useEffect(() => {
    if (!current || (tab !== 'history' && tab !== 'audit')) return
    let stale = false
    call(tab === 'history' ? 'snapshots' : 'audit', { case_id: current.case_id })
      .then(res => { if (!stale) tab === 'history' ? list(res) : review(res) })
      .catch(err => { if (!stale) fail(codeOf(err)) })
    return () => { stale = true }
  }, [current, tab])

  useEffect(() => {
    changes(undefined)
    if (tab !== 'history' || !current || !compare) { wait(false); return }
    let stale = false
    fail(''); wait(true)
    call('diff', { ...current, other_snapshot_id: compare })
      .then(res => { if (!stale) changes(res) })
      .catch(err => { if (!stale) fail(codeOf(err)) })
      .finally(() => { if (!stale) wait(false) })
    return () => { stale = true }
  }, [tab, current, compare])

  const verify = async (transfer = false) => {
    if (!current || checking) return
    check(true); fail(''); verified(undefined)
    try {
      const result = transfer ? await call('transfer', { ...current, custodian }) : await call('attest', current)
      verified(result)
      assign('')
      review(await call('audit', {case_id: current.case_id}))
    } catch (error) { fail(codeOf(error)) }
    finally { check(false) }
  }

  const tabs = [
    ['cases', Folder, t('案件', 'Cases')], ['history', History, t('快照与查询','History')],
    ['audit', ShieldCheck, t('审计','Audit')], ['access', Lock, t('权限','Access')], ['secure', Archive, t('保管','Storage')], ['jobs',Radio,t('跟踪','Jobs')],
  ] as const
  return <div className="manager">
    <div className="segment tabs">{tabs.map(([id, Icon, label]) =>
      <button key={id} data-action={'manage-' + id} aria-pressed={tab === id}
        disabled={checking || id==='access' && (!current || demoActive || historical && !selected?.protected) || (!current && (id === 'history' || id === 'audit'))}
        onClick={() => { clear(); verified(undefined); assign(''); switchTo(id); action(demoActive || viewer || historical || !current ? 'restore' : 'seal') }}>
        <Icon/>{label}
      </button>)}</div>
    {tab==='jobs' && <Jobs t={t} open={reopen}/>}
    {tab !== 'cases' && tab!=='jobs' && current && <div className="trail">
      <Folder/>{current.case_id}<ChevronRight/><code>{current.snapshot_id.slice(0,10)}</code>
      {historical && <span className="warning">{t('历史快照','Earlier snapshot')}</span>}
    </div>}
    {error && <p className="warning" role="alert">{error}</p>}
    {tab === 'cases' && <>
      <div className="caseItems">
        {cases.map(c => <button key={c.case_id} onClick={() => reopen(c.case_id)}>
          {c.protected?(c.locked?<Lock/>:<Unlock/>):<Folder size={18}/>}<div><strong>{c.case_id}</strong>
            <span className="small mono">{c.locked?t('已锁定','Locked'):c.count.toLocaleString()+' '+t('条记录', 'records')} · {utc(c.updated * 1000).slice(0,16)} UTC</span>
          </div>
          {current?.case_id === c.case_id && !historical ? <Check size={17} /> : <ChevronRight size={17}/>}
        </button>)}
      </div>
      <button className="outline" onClick={demo}><RotateCcw/>{t('打开合成演示案件', 'Open synthetic demo')}</button>
    </>}
    {tab === 'history' && current && history && <>
      <h3>{t('选择快照打开，或对比当前快照','Open a snapshot or compare with the current view')}</h3>
      <div className="listBox">
        {history.snapshots.map(s => <div className="snapRow" key={s.snapshot_id}>
          <button disabled={s.snapshot_id === current.snapshot_id} title={s.snapshot_id} className="lineItem"
            onClick={() => reopen(current.case_id, s.snapshot_id)}>
            <span><code>{s.snapshot_id.slice(0,10)}</code> {s.current && <span className="badge">{t('最新','Latest')}</span>}
              <small>{utc(s.created * 1000).slice(0,19)} UTC</small></span>
            <span>{s.count.toLocaleString()} {t('条','events')}<small>{s.source_count} {t('个来源','sources')}</small></span>
            <ArrowRight/>
          </button>
          {s.snapshot_id !== current.snapshot_id && <button className="outline" data-action="diff" aria-pressed={compare === s.snapshot_id}
            onClick={() => against(compare === s.snapshot_id ? '' : s.snapshot_id)}>
            <FileDiff/>{t('对比','Diff')}
          </button>}
        </div>)}
      </div>
      {pending && <Loader2 className="spin"/>}
      {compare && diff && <div className="diff">
        <h3>{t('当前快照相较于','Current snapshot vs')} <code>{compare.slice(0,10)}</code></h3>
        <div className="metrics">{[
          [t('新增','Added'), diff.added],[t('移除','Removed'), diff.removed],[t('变化','Changed'), diff.changed],
          [t('新增边','Edges +'), diff.added_edges],[t('移除边','Edges −'), diff.removed_edges],
        ].map(([label, n]) => <div key={label}><strong>{n}</strong><small>{label}</small></div>)}</div>
        {diff.samples.length > 0 && <details><summary>{t('事件样本，点击定位','Sample events · click to inspect')}</summary>
          {diff.samples.map(({ change, event }, i) => <button key={i} className="lineItem"
            onClick={() => reopen(current.case_id, change === 'removed' ? compare : current.snapshot_id, undefined, event.id)}>
            <span>{change} · {opInfo(event.op,t).label}</span><small>{utc(event.t)} UTC</small><ChevronRight/>
          </button>)}
        </details>}
      </div>}
      <h3>{t('查询记录，点击重放并校验','Saved queries · click to replay and verify')}</h3>
      <div className="listBox">
        {history.runs.length === 0 && <p className="muted">{t('还没有记录','No saved queries')}</p>}
        {history.runs.map(r => <button className="lineItem" key={r.run_id} data-action="history-run"
          onClick={() => reopen(current.case_id, r.snapshot_id, r)}>
          <RotateCcw/><span><code>{r.run_id.slice(0,10)}</code>
            <small>{utc(r.created * 1000).slice(0,19)} UTC</small></span>
          <span>{r.direction === 'forward' ? t('正向','Forward') : t('反向','Backward')}
            {r.strict && ' · ' + t('严格','Strict')}<small>{r.snapshot_id.slice(0,10)}</small></span><ChevronRight/>
        </button>)}
      </div>
    </>}
    {tab === 'audit' && audit && <>
      <h3 className={audit.verified ? 'linked' : 'warning'}>
        {audit.verified && <CircleCheck size={15}/>}
        {audit.verified ? t('审计摘要一致','Audit digests verified') : t('完整性未验证','Integrity not verified')}
        <span className="count">{audit.entries.length}</span>
      </h3>
      <div className="scopeTools">
        <button className="outline" data-action="attest" disabled={checking} onClick={()=>verify()}>
          {checking ? <Loader2 className="spin"/> : <ShieldCheck/>}{t('核验全部文件','Verify all files')}
        </button>
        {verification?.verified && <span className="linked" data-testid="attested">
          {verification.snapshots} {t('个快照','snapshots')} · {verification.sources} {t('个来源','sources')} · {verification.runs} {t('次查询','runs')}
        </span>}
      </div>
      <details className="clock">
        <summary>{t('登记保管人交接','Record a custody change')}</summary>
        <form onSubmit={e=>{e.preventDefault();void verify(true)}}>
          <label>{t('保管人代号（字母、数字、- 或 _）','Custodian alias (letters, digits, - or _)')}
            <input data-action="custodian" value={custodian} onChange={e=>assign(e.target.value)} maxLength={64} autoComplete="off"/>
          </label>
          <p className="muted">{t('代号将写入本地审计记录。此操作不会发送文件。','The alias will be stored in the local audit log. No files are sent.')}</p>
          <button className="primary" data-action="transfer" disabled={viewer || checking || !/^[A-Za-z0-9_-]{1,64}$/.test(custodian)}>
            {t('核验并登记','Verify & record')}
          </button>
        </form>
      </details>
      <div className="auditList">{audit.entries.map((entry,i) => <div key={i} className="lineItem">
        <span>{entry.action}{entry.action === 'transfer' && entry.detail && ' · '+entry.detail}<small>{utc(entry.at * 1000).slice(0,19)} UTC</small></span>
        <code title={entry.digest}>{entry.digest?.slice(0,12)}</code>
      </div>)}</div>
      <p className="muted">{t('核验仅反映本机记录的一致性，无法单独证明采集来源。','Local integrity alone does not verify collection provenance.')}</p>
    </>}
    {tab === 'access' && selected && current && <Access {...{selected,t,managed,reopen,eventId}} snapshot_id={current.snapshot_id}/>}
    {tab === 'secure' && <>
      <div className="segment tabs">{([['seal',Lock,t('加密备份','Encrypt')],['restore',Unlock,t('恢复备份','Restore')],
        ['remove',Trash2,t('删除案件','Delete case')]] as const).map(([mode,Icon,label]) => <button
          key={mode} aria-pressed={method === mode} data-action={'storage-'+mode}
          disabled={mode !== 'restore' && (historical || !selected || demoActive || viewer || mode==='remove' && selected.protected)}
          onClick={() => { clear(); action(mode) }}><Icon/>{label}</button>)}
      </div>
      <form onSubmit={e => {
        e.preventDefault()
        if (!disabled) managed(method, method === 'remove' ? { ...current, confirm: name }
          : method === 'restore' ? { case_id: name, password } : { ...current, password })
      }}>
        {method === 'remove' ? <>
          <p className="warning">{t('永久删除应用保管的所有案件副本、快照及查询。外部原件和导出报告不会被删除。',
            'Permanently delete managed copies, snapshots and queries. External source files and exported reports are preserved.')}</p>
          <label>{t('输入案件 ID 确认删除','Type the case ID to confirm deletion')}
            <input value={name} required autoComplete="off" onChange={e => identify(e.target.value)}/>
          </label>
        </> : <>
          <p className="muted">{method === 'seal'
            ? selected?.protected ? t('此归档有独立密码。恢复归档会创建普通案件，需重新配置访问权限。','The archive uses a separate password. Restoring creates a regular case. Configure access again after restoring.') : t('另存加密归档。工作目录中的副本仍为明文。请妥善保存密码，丢失后无法找回。','Save an encrypted archive. Working copies remain unencrypted. Keep your password safe. It cannot be recovered.')
            : t('从 .tgcase 恢复原案件。已存在的案件不会被覆盖。','Restore a .tgcase archive with its original ID. Existing cases cannot be overwritten.')}</p>
          {method === 'restore' && <label>{t('原案件 ID','Original case ID')}
            <input value={name} required autoComplete="off" maxLength={64} onChange={e => identify(e.target.value)}/>
            {name && wrongId && <small className="warning">{t('ID 无效或已存在','Invalid or existing ID')}</small>}
          </label>}
          <label>{t('归档密码（至少 12 个字符）','Archive password (at least 12 characters)')}
            <input value={password} required type="password" autoComplete="new-password" onChange={e => secret(e.target.value)}/>
          </label>
          {method === 'seal' && <label>{t('确认归档密码','Repeat password')}
            <input value={repeat} required type="password" autoComplete="new-password" onChange={e => repeatSecret(e.target.value)}/>
            {repeat && repeat !== password && <small className="warning">{t('密码不一致','Passwords do not match')}</small>}
          </label>}
        </>}
        <div className="actions"><button data-action="managed" className={method === 'remove' ? 'outline danger' : 'primary'} disabled={disabled}>
          {method === 'remove' ? t('永久删除','Delete permanently') : method === 'restore' ? t('选择归档并恢复','Choose archive & restore') : t('选择备份目录','Choose folder')}
        </button></div>
      </form>
    </>}
    {((tab === 'audit' && !audit) || (tab === 'history' && !history)) && !error && <Loader2 size={17} className="spin"/>}
  </div>
}
