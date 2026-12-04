/** Prompts 资产 API */

import { apiGet, apiPost, apiPut, apiDelete } from '@/api/client'

export interface PromptItem {
  id: string
  key: string
  name: string
  template: string
  agent_id: string | null
  variables_json: string
  version: number
  tags: string
  updated_at: string
}

export interface PromptCreatePayload {
  key: string
  name: string
  template: string
  agent_id?: string | null
  variables_json?: string
  tags?: string
}

export interface PromptVersionItem {
  version: number
  template: string
  variables_json: string
  tags: string
  created_at: string
}

export async function listPrompts(agentId?: string): Promise<{ items: PromptItem[] }> {
  const params = agentId ? { agent_id: agentId } : undefined
  return apiGet<{ items: PromptItem[] }>('/prompts', params)
}

export async function getPrompt(id: string): Promise<PromptItem> {
  return apiGet<PromptItem>(`/prompts/${encodeURIComponent(id)}`)
}

export async function createPrompt(payload: PromptCreatePayload): Promise<{ id: string; version: number }> {
  return apiPost<{ id: string; version: number }>('/prompts', payload)
}

export async function updatePrompt(id: string, payload: PromptCreatePayload): Promise<{ id: string; version: number }> {
  return apiPut<{ id: string; version: number }>(`/prompts/${encodeURIComponent(id)}`, payload)
}

export async function deletePrompt(id: string): Promise<{ ok: boolean }> {
  return apiDelete<{ ok: boolean }>(`/prompts/${encodeURIComponent(id)}`)
}

export async function listPromptVersions(
  id: string,
): Promise<{ items: PromptVersionItem[] }> {
  return apiGet<{ items: PromptVersionItem[] }>(
    `/prompts/${encodeURIComponent(id)}/versions`,
  )
}

export async function rollbackPrompt(
  id: string,
  version: number,
): Promise<{ id: string; version: number; rolled_back_to: number }> {
  return apiPost(`/prompts/${encodeURIComponent(id)}/rollback`, { version })
}
