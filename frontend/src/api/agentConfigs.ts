/** Agent 配置实例 API（P8：业务参数收敛 params） */

import { apiDelete, apiGet, apiPost, apiPut } from '@/api/client'

export interface AgentConfigItem {
  id: string
  key: string
  name: string
  agent_id: string
  enabled: boolean
  params_json: string           // P8：业务参数 JSON（前端优先使用）
  model_overrides_json: string
  schedule_json: string
  tier: string
  priority: number
  timeout_s: number
  updated_at: string
}

export interface AgentConfigCreatePayload {
  key: string
  name: string
  agent_id: string
  enabled?: boolean
  /** P8 优先：业务参数 dict，将过 config_schema 校验 */
  params?: Record<string, unknown>
  /** 兼容：旧 defaults_json 字符串，内部会解析后合入 params */
  defaults_json?: string
  model_overrides_json?: string | Record<string, unknown>
  schedule_json?: string | Record<string, unknown>
  tier?: string
  priority?: number
  timeout_s?: number
}

export interface AgentConfigUpdatePayload {
  /** P1：允许重命名配置 */
  name?: string
  enabled?: boolean
  params?: Record<string, unknown>
  model_overrides_json?: string | Record<string, unknown>
  schedule_json?: string | Record<string, unknown>
  tier?: string
  priority?: number
  timeout_s?: number
}

export async function listAgentConfigs(): Promise<{ items: AgentConfigItem[] }> {
  return apiGet<{ items: AgentConfigItem[] }>('/agent-configs')
}

export async function createAgentConfig(payload: AgentConfigCreatePayload): Promise<{ id: string; key: string; params?: Record<string, unknown> }> {
  return apiPost<{ id: string; key: string; params?: Record<string, unknown> }>('/agent-configs', payload)
}

export async function updateAgentConfig(id: string, payload: AgentConfigUpdatePayload): Promise<{ ok: boolean }> {
  return apiPut<{ ok: boolean }>(`/agent-configs/${encodeURIComponent(id)}`, payload)
}

export async function deleteAgentConfig(id: string): Promise<{ ok: boolean }> {
  return apiDelete<{ ok: boolean }>(`/agent-configs/${encodeURIComponent(id)}`)
}
