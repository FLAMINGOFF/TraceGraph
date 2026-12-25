import {
  Cable, CircleDot, FileInput, FileOutput, FilePen, Network, Radio, Share2, Waypoints,
} from 'lucide-react'

export type EventRow = {
  id: string
  origin_id: string
  t: number
  lo: number
  hi: number
  host: string
  actor: string | null
  pid: number | null
  op: string
  object: string | null
  kind: string
}

export type CaseRef = { case_id: string; snapshot_id: string }
export type CaseItem = CaseRef & { count: number; updated: number }
export type Params = {
  direction: 'forward' | 'backward'
  strict: boolean
  start?: number
  end?: number
  max_hops: number
  max_events: number
}
export type Trace = {
  events: EventRow[]
  context: EventRow[]
  links: [string, string, string][]
  issues: string[]
  boundaries?: string[]
  truncated: boolean
  reason: string | null
  run_id: string
  continuation?: string
}
export type Evidence = {
  verified: boolean
  line_no: number
  source_id: string
  raw: string
  rules: string[]
  issues: string[]
}
export type Translate = (zh: string, en: string) => string
export const defaults: Params = { direction: 'backward', strict: false, max_hops: 6, max_events: 100 }

export const abbreviated = (str: string, limit = 18) =>
  str.length <= limit ? str : str.slice(0, limit - 6) + '…' + str.slice(-5)

export function utc(us: number) {
  const d = new Date(Math.floor(us / 1000))
  return isNaN(d.valueOf()) ? String(us) : d.toISOString().replace('T', ' ').slice(0, -1)
    + String((us % 1000 + 1000) % 1000).padStart(3, '0')
}
export const time = (us: number) => utc(us).slice(11, 23) || String(us)

export function opInfo(op: string, t: Translate) {
  const ops: Record<string, [typeof FileInput, string, string]> = {
    read: [FileInput, t('读取文件', 'File read'), 'blue'],
    replace: [FileOutput, t('完整写入', 'Full write'), 'green'],
    partial: [FilePen, t('局部写入', 'Partial write'), 'orange'],
    create: [Waypoints, t('创建进程', 'Process start'), 'purple'],
    send: [Share2, t('网络发送', 'Network send'), 'purple'],
    receive: [Cable, t('网络接收', 'Network receive'), 'purple'],
    flow: [Radio, t('流量记录', 'Flow record'), 'purple'],
    bro: [Network, t('网络观测', 'Network record'), 'purple'],
  }
  const [Icon, label, tone] = Object.hasOwn(ops, op) ? ops[op] :
    [CircleDot, t('其他观测', 'Observation'), 'blue'] as const
  return { Icon, label, tone }
}

export function relation(kind: string, t: Translate) {
  switch (kind) {
    case 'actor': return t('进程候选', 'Candidate')
    case 'version': return t('文件版本', 'Version')
    case 'network': return t('网络关联', 'Network')
    case 'create': return t('进程创建', 'Process')
    default: return kind
  }
}

export function eventTitle(e: EventRow) {
  return e.object || e.actor || e.origin_id || e.id
}

export type View = (row: EventRow) => EventRow
export const original: View = row => row

// Display labels live only for the open snapshot. Keep original event IDs on
// the query objects and callbacks so toggling privacy never changes analysis.
export function privateView(): View {
  const labels = new Map<string, string>()
  const alias = (prefix: string, ...parts: string[]) => {
    const key = JSON.stringify([prefix, ...parts])
    if (!labels.has(key)) labels.set(key, prefix + '-' + String(labels.size + 1).padStart(3, '0'))
    return labels.get(key)!
  }
  return row => {
    const id = alias('E', row.id)
    return { ...row, id, origin_id: id, host: alias('H', row.host), pid: null,
      actor: row.actor ? alias('P', row.host, row.actor) : null,
      object: row.object ? alias(row.op === 'create' ? 'P' : 'O', row.host, row.object) : null }
  }
}
