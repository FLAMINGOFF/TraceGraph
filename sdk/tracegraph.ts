/** Same-origin HTTPS, browser-managed client certificate, no token storage or retries. */
export type Login = {password: string, assertion?: string, nonce?: string}
type Commands = {
  search: {text?: string, limit?: number, offset?: number},
  trace: {seed: string, strict?: boolean, max_hops?: number, max_events?: number, direction?: 'forward'|'backward'},
  timeline: {start?: number, end?: number, limit?: number},
  notes: Record<string, never>, tasks: Record<string, never>,
  note: {text: string, event_id?: string, assignee?: string}
}
const methods = new Set(['search','trace','timeline','notes','tasks','note'])
async function post(path: string, packet: unknown) {
  const body = JSON.stringify(packet)
  if (location.protocol !== 'https:' || new TextEncoder().encode(body).length > 65536) throw Error('INVALID_REQUEST')
  const response = await fetch('/v1/'+path, {method:'POST', mode:'same-origin', redirect:'error', cache:'no-store',
    headers:{'Content-Type':'application/json'}, body, signal: AbortSignal.timeout(150000)})
  const length = Number(response.headers.get('Content-Length'))
  if (!response.ok || !Number.isSafeInteger(length) || length < 2 || length > 8388608) throw Error('UNAVAILABLE')
  const result: unknown = await response.json()
  if (!result || typeof result !== 'object') throw Error('INVALID_RESPONSE')
  return result
}
export async function challenge(): Promise<string> {
  const r=await post('challenge', {})
  if (!('nonce' in r) || typeof r.nonce !== 'string' || !/^[0-9a-f]{48}$/.test(r.nonce)) throw Error('INVALID_CHALLENGE')
  return r.nonce
}
export async function call<K extends keyof Commands>(method: K, params: Commands[K], auth: Login): Promise<unknown> {
  if (!methods.has(method)) throw Error('UNKNOWN_OPERATION')
  const r=await post(method, {...auth,params})
  if (!('result' in r)) throw Error('INVALID_RESPONSE')
  return r.result
}
