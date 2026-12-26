import { invoke } from '@tauri-apps/api/core'

export async function call(method: string, params: Record<string,unknown> = {}): Promise<any> {
  try {
    const result=await invoke("dispatch", { method, params })
    if(params.case_id)window.dispatchEvent(new CustomEvent('tg-use',{detail:params.case_id}))
    return result
  } catch (error) {
    const issue=error instanceof Error ? error : new Error(String(error))
    if(issue.message==='CASE_LOCKED'||issue.message==='PROTECTED_CASE_CHANGED') window.dispatchEvent(new CustomEvent('tg-lock',{detail:params.case_id}))
    throw issue
  }
}
