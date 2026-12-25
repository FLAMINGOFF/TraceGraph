import { ReactNode, useEffect, useRef, useState } from 'react'
import { Check, ChevronRight, FileUp, Folder, FolderPlus, Play, X } from 'lucide-react'
import { CaseItem, Params, Translate, defaults, utc } from './model'

export type DialogName = 'cases' | 'import' | 'limits' | 'export'

type DialogProps = {
  name: DialogName
  t: Translate
  cases: CaseItem[]
  current?: CaseItem
  close: () => void
  query: Params
  truncated: boolean
  apply: (query: Params) => void
  openCase: (id: string) => void
  demo: () => void
  add: (id: string, kind: string) => void
  confirmExport: () => void
}

function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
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
        <button className="icon" aria-label="×" onClick={close}><X/></button>
      </div>
      {children}
    </div>
  </dialog>
}

const dateText = (us?: number) => us == null ? '' : utc(us).slice(0, 23).replace(' ', 'T')
const parseTime = (value: string) => value ? Date.parse(value + 'Z') * 1000 : undefined

export default function Dialogs({ name, t, cases, current, close, query, truncated, apply, openCase, demo, add, confirmExport }: DialogProps) {
  const [params, change] = useState(query)
  const [kind, source] = useState('replay')
  const [existing, append] = useState('')
  const [newId, nameCase] = useState('')
  const invalid = !!newId && (!/^[A-Za-z0-9_-]{1,64}$/.test(newId) ||
    /^(CON|AUX|PRN|NUL|COM[0-9]|LPT[0-9])$/i.test(newId) ||
    cases.some(c => c.case_id.toLowerCase() === newId.toLowerCase()) || newId.toLowerCase() === 'demo-01')
  const rangeError = params.start != null && params.end != null && params.start >= params.end
  const resume = truncated && query.start === params.start && query.end === params.end &&
    (query.max_events !== params.max_events || query.max_hops !== params.max_hops)
  const nonDemo = cases.filter(c => c.case_id !== 'Demo-01')

  if (name === 'cases') return <Modal title={t('本地案件', 'Local cases')} close={close}>
    <div className="caseItems">
      {cases.map(c => <button key={c.case_id} onClick={() => openCase(c.case_id)}>
        <Folder size={18}/><div><strong>{c.case_id}</strong>
          <span className="small mono">{c.count.toLocaleString()} {t('条记录', 'records')} · {utc(c.updated * 1000).slice(0,16)} UTC</span>
        </div>
        {current?.case_id === c.case_id ? <Check size={17} /> : <ChevronRight size={17}/>}
      </button>)}
    </div>
    <button className="outline" onClick={demo}><Play/>{t('打开合成演示案件', 'Open synthetic demo')}</button>
  </Modal>
  if (name === 'import') return <Modal title={t('导入本地数据', 'Import local data')} close={close}>
    <form onSubmit={e => {e.preventDefault(); add(existing || newId, kind)}}>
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
      <label>{t('数据格式', 'Source format')}
        <select value={kind} onChange={e => source(e.target.value)}>
          <option value="replay">Replay · {t('规范化事件', 'Normalized events')}</option>
          <option value="ecar">eCAR · {t('终端记录', 'Endpoint events')}</option>
          <option value="ecar-bro">eCAR-Bro · {t('关联表', 'Flow mapping')}</option>
          <option value="bro">Bro / Zeek · {t('网络观测', 'Network observations')}</option>
        </select>
      </label>
      <p className="muted">{t('选择已获授权的 JSONL 文件，每行一个对象。应用在本地保存副本，追加数据将保留之前的快照。', 'Select an authorized JSONL file with one record per line. A copy is kept locally. Appending retains prior snapshots.')}</p>
      <div className="actions">
        <button type="button" className="outline" onClick={close}>{t('取消','Cancel')}</button>
        <button className="primary" disabled={!existing && (invalid || !newId)}>
          {existing ? <FileUp/> : <FolderPlus/>}{t('选择文件并导入','Choose file & import')}
        </button>
      </div>
    </form>
  </Modal>

  if (name === 'export') return <Modal title={t('导出脱敏报告', 'Export redacted report')} close={close}>
    <p>{t('将当前查询的脱敏结果、证据索引和校验清单保存在本机。原始日志不会随报告导出。', 'Save the redacted result, evidence index and verification manifest for the current query on this device. Raw logs are excluded.')}</p>
    <div className="actions">
      <button className="outline" onClick={close}>{t('取消','Cancel')}</button>
      <button className="primary" onClick={confirmExport}>{t('选择目录','Choose folder')}</button>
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
