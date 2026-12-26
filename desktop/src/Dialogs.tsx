import { ReactNode, useEffect, useRef, useState } from 'react'
import { FileUp, FolderPlus, FileText, Check, X } from 'lucide-react'
import { CaseActions, Manager } from './Manager'
import { Credentials, validLogin } from './Access'
import {useApproval} from './Approvals'
import { Live } from './Live'
import { CaseItem, CaseRef, Clock, ImportOptions, ExportOptions, Params, Translate, defaults, utc } from './model'

export type DialogName = 'cases' | 'import' | 'limits' | 'export'

type DialogProps = CaseActions & {
  eventId?:string;runId?:string
  name: DialogName
  t: Translate
  cases: CaseItem[]
  current?: CaseRef
  close: () => void
  query: Params
  truncated: boolean
  apply: (query: Params) => void
  path: string[]
  clock: Clock
  demo: () => void
  add: (id: string, kind: string, clock: ImportOptions) => void
  confirmExport: (options: ExportOptions) => void
}

export function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  return <dialog ref={dialog} onCancel={close} aria-labelledby="modal-title"
    onClick={e => { if (e.target === e.currentTarget) close() }}>
    <div className="modal">
      <div className="nameBar">
        <h2 id="modal-title">{title}</h2>
        <button className="icon" aria-label={document.documentElement.lang==='en'?'Close':'关闭'} onClick={close}><X/></button>
      </div>
      {children}
    </div>
  </dialog>
}

const dateText = (us?: number) => us == null ? '' : utc(us).slice(0, 23).replace(' ', 'T')
const parseTime = (value: string) => value ? Date.parse(value + 'Z') * 1000 : undefined

export default function Dialogs({ runId, eventId, name, t, cases, current, close, query, truncated, apply, reopen, managed, demo, add, path, clock, confirmExport }: DialogProps) {
  const [params, change] = useState(query)
  const approval=useApproval(t,name==='export'?cases.find(c=>c.case_id===current?.case_id):undefined,runId||'',current?.snapshot_id||'','export')
  const [kind, source] = useState('replay')
  const [existing, append] = useState('')
  const [newId, nameCase] = useState('')
  const invalid = !!newId && (!/^[A-Za-z0-9_-]{1,64}$/.test(newId) ||
    /^(CON|AUX|PRN|NUL|COM[0-9]|LPT[0-9])$/i.test(newId) ||
    cases.some(c => c.case_id.toLowerCase() === newId.toLowerCase()) || newId.toLowerCase() === 'demo-01')
  const rangeError = params.start != null && params.end != null && params.start >= params.end
  const resume = truncated && query.start === params.start && query.end === params.end &&
    (query.max_events !== params.max_events || query.max_hops !== params.max_hops)
  const nonDemo = cases.filter(c => c.case_id !== 'Demo-01' && !c.locked && c.role!=='viewer')
  const [protect,secure]=useState(false), [user,onUser]=useState(''), [password,onPassword]=useState(''), [repeat,onRepeat]=useState('')
  const [plugin,configure]=useState('{"name":"myapp","fields":{"time":"event.ts","action":"method","host":"server","principal":"user","resource":"asset"},"time_format":"iso"}')
  const [background,runInBackground]=useState(false)
  const [follow,listen]=useState(false), [live,start]=useState<ImportOptions & {case_id:string;kind:string}>()
  const canFollow=!!existing && !['evtx','pcap'].includes(kind)
  const [brief,include]=useState(false)
  const validCreate=!protect || validLogin(user,password) && password===repeat

  const [offset, setOffset] = useState(clock.offset_us?.toString() ?? '')
  const [spread, setSpread] = useState(clock.uncertainty_us?.toString() ?? '')
  const validClock = [offset,spread].every(s => !s || /^-?\d+$/.test(s) && Number.isSafeInteger(Number(s))) && Number(spread) >= 0
  const [scoped, scope] = useState(!!path.length)
  const [minimal, redact] = useState(false)
  const [formats, setFormats] = useState<string[]>([])
  if (name === 'cases') return <Modal title={t('案件管理', 'Case manager')} close={close}>
    <Manager eventId={eventId} t={t} current={current} cases={cases} demo={demo} reopen={reopen} managed={managed}/>
  </Modal>
  if (live) return <Modal title={t('跟踪本地文件','Follow local file')} close={close}>
    <Live options={live} t={t} close={close} open={()=>reopen(live.case_id)}/>
  </Modal>
  if (name === 'import') return <Modal title={t('导入本地数据', 'Import local data')} close={close}>
    <form onSubmit={e=>{
      e.preventDefault()
      if(!validClock||!existing&&(!newId||invalid||!validCreate)) return
      const options:ImportOptions={offset_us:offset?Number(offset):undefined,uncertainty_us:spread?Number(spread):undefined,
        ...(kind==='plugin'?{plugin}:{}),...(!existing&&protect?{user,password}:{})}
      if(canFollow&&follow&&background) managed('watch',{...options,case_id:existing,kind})
      else if(canFollow&&follow) start({...options,case_id:existing,kind})
      else add(existing||newId,kind,options)
    }}>
      <label>{t('案件', 'Case')}
        <select value={existing} onChange={e => append(e.target.value)}>
          <option value="">{t('新建案件','Create a case')}</option>
          {nonDemo.map(c => <option key={c.case_id} value={c.case_id}>
            {t('追加到 ', 'Append to ')}{c.case_id}
          </option>)}
        </select>
      </label>
      {!existing && <label>{t('新案件 ID', 'New case ID')}
        <input autoFocus autoComplete="off" required value={newId} onChange={e => nameCase(e.target.value)}
          maxLength={64} placeholder="Case-001" />
        <span className={invalid ? 'warning' : 'small'}>{invalid ? t('案件 ID 无效或已存在', 'Invalid or existing case ID') :
          t('1–64 个英文字母、数字、连字符或下划线', '1–64 letters, numbers, dashes or underscores')}</span>
      </label>}
      {!existing&&<>
        <label className="tick"><input type="checkbox" data-action="encrypted" checked={protect} onChange={e=>secure(e.target.checked)}/>
          {t('从首次导入开始加密，创建管理员','Encrypt from first import · create admin')}</label>
        {protect&&<>
          <p className="warning">{t('请妥善保管密码，丢失后无法找回。','Keep this password safe. It cannot be recovered.')}</p>
          <Credentials {...{user,onUser,password,onPassword,repeat,onRepeat,t}}/>
        </>}
      </>}
      <label>{t('数据格式', 'Source format')}
        <select value={kind} onChange={e => source(e.target.value)}>
          <option value="replay">Replay · {t('规范化事件', 'Normalized events')}</option>
          <option value="evtx">Windows EVTX · .evtx / JSONL</option>
          <option value="sysmon">Sysmon · JSONL</option>
          <option value="auditd">Linux auditd · audit.log / JSONL</option>
          <option value="zeek">Zeek conn · TSV / JSONL</option>
          <option value="suricata">Suricata EVE · JSONL</option>
          <option value="pcap">PCAP · {t('数据包元数据','Packet metadata')}</option>
          <option value="cloudtrail">AWS CloudTrail · JSONL</option>
          <option value="azure">Azure Activity · JSONL</option>
          <option value="gcp">Google Cloud Audit · JSONL</option>
          <option value="guardduty">Amazon GuardDuty · JSONL</option>
          <option value="aws-vpc">AWS VPC Flow Logs · JSONL</option>
          <option value="gcp-vpc">Google VPC Flow Logs · JSONL</option>
          <option value="entra">Microsoft Entra · JSONL</option>
          <option value="defender">Microsoft Defender · JSONL</option>
          <option value="ad">Active Directory · JSONL</option>
          <option value="k8s-audit">Kubernetes Audit · JSONL</option>
          <option value="k8s-pod">Kubernetes Pod · JSONL</option>
          <option value="docker">Docker Events · JSONL</option>
          <option value="plugin">{t('自定义字段映射','Custom field map')} · JSONL</option>
          <option value="ecar">eCAR · {t('终端记录', 'Endpoint events')}</option>
          <option value="ecar-bro">eCAR-Bro · {t('关联表', 'Flow mapping')}</option>
          <option value="bro">OpTC Bro · {t('网络观测', 'Network observations')}</option>
        </select>
      </label>
      {kind==='plugin'&&<label>{t('字段映射 JSON','Field mapping JSON')}
        <textarea data-action="mapping" className="mono" value={plugin} required rows={5} onChange={e=>configure(e.target.value)}/>
        <small>{t('必填字段 time、action、host。时间格式可选 iso、s、ms 或 us。','Include time, action and host. Use iso, s, ms or us for time_format.')}</small>
      </label>}
      {canFollow&&<label className="tick"><input type="checkbox" checked={follow} data-action="follow" onChange={e=>listen(e.target.checked)}/>
        {t('持续导入新增行（仅 JSONL / audit.log）','Follow appended lines (JSONL or audit.log)')}</label>}
      {canFollow&&follow&&<label className="tick"><input type="checkbox" checked={background} data-action="background"
        onChange={e=>runInBackground(e.target.checked)}/>
        {t('在后台运行，前往案件管理 → 跟踪查看','Run in background · view in Case manager → Jobs')}</label>}
      <details className="clock" open={clock.offset_us !== undefined}>
        <summary>{t('来源时钟校正（可选）','Source clock correction (optional)')}</summary>
        <div className="fields">
          <label>{t('偏移量 (μs)','Offset (μs)')}<input inputMode="numeric" placeholder="0" value={offset} onChange={e=>setOffset(e.target.value)}/></label>
          <label>{t('不确定度 ± (μs)','Uncertainty ± (μs)')}<input inputMode="numeric" placeholder="0" value={spread} onChange={e=>setSpread(e.target.value)}/></label>
        </div>
        <small>{t('仅适用于此文件，校正时间 = 原时间 + 偏移量。','This file only. Corrected time = original time + offset.')}</small>
        {!validClock && <p className="warning">{t('请使用整数微秒，不确定度须非负。','Use integers and nonnegative uncertainty.')}</p>}
      </details>
      <p className="muted">{t('仅选择已授权的本地文件。导入会保留原件副本，追加后仍可打开旧快照。', 'Use authorized files only. Originals are copied locally. Previous snapshots remain available when appending.')}</p>
      <div className="actions">
        <button type="button" className="outline" onClick={close}>{t('取消','Cancel')}</button>
        <button className="primary" disabled={!validClock || (!existing && (invalid || !newId || !validCreate))}>
          {existing ? <FileUp/> : <FolderPlus/>}{canFollow&&follow?t('选择文件并跟踪','Choose file & follow'):t('选择文件并导入','Choose file & import')}
        </button>
      </div>
    </form>
  </Modal>

  if (name === 'export') return <Modal title={t('导出脱敏报告', 'Export redacted report')} close={close}>
    <h3>{t('报告范围','Scope')}</h3>
    <div className="segment tabs">
      <button aria-pressed={!scoped} data-action="all-events" onClick={() => scope(false)}>{t('整个查询','Full query')}</button>
      <button aria-pressed={scoped} disabled={!path.length} data-action="only-path" onClick={() => scope(true)}>
        {t('选定路径','Selected path')}{!!path.length && ' · ' + path.length}
      </button>
    </div>
    {!path.length && <p className="muted">{t('选中图中关联节点，再点击“聚焦路径”可仅导出该路径。', 'Choose a connected node and focus its path to enable a path-only report.')}</p>}
    <h3>{t('隐私级别', 'Privacy')}</h3>
    <div className="segment tabs">
      <button data-action="standard" aria-pressed={!minimal} onClick={() => redact(false)}>{t('标准脱敏', 'Standard')}</button>
      <button data-action="minimal" aria-pressed={minimal} onClick={() => redact(true)}>{t('最少信息', 'Minimal')}</button>
    </div>
    <p className="muted">{minimal
      ? t('排除时间、来源定位和原始行摘要。仍保留化名及复核摘要。','Omits timestamps, source coordinates and record digests. Aliases and verification hashes remain.')
      : t('保留事件时间、来源定位和原始行摘要，方便核对。','Includes event times, source coordinates and record digests for review.')}</p>
    <label className="tick"><input type="checkbox" checked={!scoped&&brief} disabled={scoped} onChange={e=>include(e.target.checked)}/>
      {t('附双语调查简报（仅整个查询）','Add bilingual brief (full query only)')}</label>
    <h3>{t('附加格式', 'Additional formats')}</h3>
    <div className="formatPicker">
      {['html','docx','pdf'].map(k => <button className="outline" data-action={'format-' + k} key={k}
        aria-pressed={formats.includes(k)} onClick={() => setFormats(formats.includes(k) ? formats.filter(v => v !== k) : [...formats, k])}>
        {formats.includes(k) ? <Check/> : <FileText/>}{k.toUpperCase()}
      </button>)}
    </div>
    <p className="muted">{t('默认包含 Markdown 摘要、证据索引、查询与校验清单。排除日志原文，分享前请检查仍可识别的信息。', 'Includes Markdown, evidence index, query and checksums. Raw logs are excluded. Review for identifying details before sharing.')}</p>
    {approval.field}
    <div className="actions">
      <button className="outline" onClick={close}>{t('取消','Cancel')}</button>
      <button className="primary" disabled={approval.blocked} onClick={() => confirmExport({ task:approval.task, brief:!scoped&&brief, event_ids: scoped ? path : undefined, formats, privacy: minimal ? 'minimal' : 'standard' })}>{t('选择目录','Choose folder')}</button>
    </div>
  </Modal>

  return <Modal title={t('时间窗口与查询限制', 'Time window and limits')} close={close}>
    <form onSubmit={e => {e.preventDefault(); apply(params)}}>
      <div className="fields">
        <label>{t('最大跳数', 'Max hops')}
          <input type="number" min={0} max={32} required value={Number.isFinite(params.max_hops) ? params.max_hops : ''}
            onChange={e => change({ ...params, max_hops: e.target.valueAsNumber })} />
        </label>
        <label>{t('事件上限', 'Max events')}
          <input type="number" min={1} max={300} required value={Number.isFinite(params.max_events) ? params.max_events : ''}
            onChange={e => change({ ...params, max_events: e.target.valueAsNumber })} />
        </label>
      </div>
      <label>{t('起始时间 UTC（含）', 'Start UTC (inclusive)')}
        <input type="datetime-local" step=".001" value={dateText(params.start)}
          onChange={e => change({ ...params, start: parseTime(e.target.value) })}/>
      </label>
      <label>{t('截止时间 UTC（不含）', 'End UTC (exclusive)')}
        <input type="datetime-local" step=".001" value={dateText(params.end)}
          onChange={e => change({ ...params, end: parseTime(e.target.value) })}/>
      </label>
      <p className={rangeError ? 'warning' : 'muted'}>{rangeError ? t('截止时间必须晚于起始时间。','End must be after start.') :
        t('留空表示不设时间限制。起点需要在查询窗口内。','Leave blank for all times. The window must include the seed.')}</p>
      <div className="actions">
        <button type="button" className="outline" onClick={() => change({ ...defaults, direction: query.direction, strict: query.strict })}>{t('重置','Reset')}</button>
        <button className="primary" disabled={rangeError}>{resume ? t('调整并续查', 'Continue trace') : t('应用并查询','Apply & trace')}</button>
      </div>
    </form>
  </Modal>
}
