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
export type CaseItem = CaseRef & { count: number; updated: number; protected?:boolean; locked?:boolean; user?:string; role?:string }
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
  coordinate?: string; offset?: number; offset_us?: number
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
    process: [Waypoints, t('进程活动','Process'), 'purple'],
    activity: [CircleDot, t('系统活动','Activity'), 'blue'],
    auth: [Waypoints, t('身份验证','Auth'), 'orange'],
    file: [FileInput, t('文件活动','File'), 'blue'],
    dns: [Network, t('域名解析','DNS'), 'purple'],
    cloud: [Network, t('云端活动','Cloud'), 'blue'],
    audit: [FileInput, t('审计记录','Audit'), 'blue'],
    packet: [Cable, t('网络数据包','Packet'), 'purple'],
    alert: [Radio, t('告警','Alert'), 'orange'],
    other: [CircleDot, t('其他观测', 'Observation'), 'blue'],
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

export type Clock = { offset_us?: number; uncertainty_us?: number }
export type ImportOptions = Clock & {plugin?:string;user?:string;password?:string}
export type ExportOptions = { task?:string; brief?:boolean; event_ids?: string[]; formats: string[]; privacy: 'standard' | 'minimal' }
export type Snapshot = { snapshot_id: string; created: number; count: number; source_count: number; current: boolean }
export type Run = Partial<Params> & { snapshot_id: string; run_id: string; created: number; seed: string }
export type Finding = { event_id: string; title: string; level: string; rule_id: string; techniques: string[] }
export type Scan = { findings: Finding[]; scanned: number; next_offset: number | null }
export type Analysis = {
  findings: Finding[]
  ranking: { event_id: string; score: number; reasons: string[]; gnn_score: number | null }[]
  paths: { event_ids: string[]; relations: string[]; score: number; candidates: number }[]
  groups: { id: string; op: string; event_ids: string[] }[]
  edge_scores: { src: string; dst: string; kind: string; score: number; reasons: string[] }[]
  calibration: { offset_us: number; uncertainty_us: number; count: number } | null
  truncated: boolean; model: string | null
}

export function codeOf(err: unknown) {
  const content = err instanceof Error ? err.message : String(err)
  return /^[A-Z_0-9]{1,64}$/.test(content) ? content : 'REQUEST_FAILED'
}

// Restrict the report/spotlight to one directed path. Never connect two
// unrelated branches through a shared child, even when they share a host.
export function pathBetween(trace: Trace, seed: string, target?: string) {
  if (!target || seed === target) return []
  const route = (start: string, end: string) => {
    const next = new Map<string, string[]>()
    for (const [a,b] of trace.links) {
      if (!next.has(a)) next.set(a, [])
      next.get(a)!.push(b)
    }
    const queue = [start]
    const prev = new Map<string, string>()
    for (const id of queue) for (const child of next.get(id) || []) {
      if (child === start || prev.has(child)) continue
      prev.set(child, id)
      if (child === end) {
        const path = [end]
        while (path[0] !== start) path.unshift(prev.get(path[0])!)
        return path
      }
      queue.push(child)
    }
    return []
  }
  const path = route(seed, target)
  return path.length ? path : route(target, seed)
}
