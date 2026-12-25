import { invoke } from '@tauri-apps/api/core'

export async function call(method: string, params: Record<string,unknown> = {}): Promise<any> {
  try {
    return await invoke("dispatch", { method, params })
  } catch (error) {
    throw error instanceof Error ? error : new Error(String(error))
  }
}
