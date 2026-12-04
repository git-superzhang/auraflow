/* Gateway + Model Calls API client */

import { apiGet, apiPost } from './client'

export interface LaneCallItem {
  req_id: string
  priority: number
  acquired_at: number | null
  enqueued_at: number | null
  source: string | null
  agent_id: string | null
  task_id: string | null
  run_id: string | null
}

export interface LaneState {
  key: string
  max_concurrency: number
  in_flight: number
  waiting: number
  paused: boolean
  paused_reason: string
  breaker_state: string
  breaker_failure_count: number
  breaker_total_count: number
  estimated_wait_s: number
  interactive_pending: boolean
  in_flight_items: LaneCallItem[]
  waiting_items: LaneCallItem[]
}

export interface ModelCallLogItem {
  id: string
  call_id: string
  ts_queued: string
  ts_started: string | null
  ts_finished: string | null
  source: string
  priority: number
  request_id: string | null
  message_id: string | null
  task_id: string | null
  run_id: string | null
  agent_id: string | null
  target: string
  registry_key: string | null
  provider_key: string
  model_id: string | null
  op: string
  status: string
  attempt: number
  error_type: string | null
  http_status: number | null
  queue_wait_ms: number
  ttft_ms: number | null
  duration_ms: number | null
  prompt_tokens: number
  completion_tokens: number
  tokens_per_sec: number | null
  batch_size: number | null
  prompt_preview: string
  output_preview: string
  options_json: string
  detail_ref: string | null
}

export interface ModelCallStats {
  total: number
  success: number
  error: number
  total_prompt_tokens: number
  total_completion_tokens: number
  avg_duration_ms: number
  avg_queue_wait_ms: number
  by_provider: Record<string, number>
  by_op: Record<string, number>
}

export interface CallActionResponse {
  success: boolean
  req_id: string
  lane_key: string
  message: string
}

export async function fetchLanes(): Promise<LaneState[]> {
  const resp = await apiGet<{ lanes: LaneState[] }>('/gateway/lanes')
  return resp.lanes
}

export async function pauseLane(key: string, reason: string = 'maintenance'): Promise<LaneState> {
  return apiPost<LaneState>(`/gateway/lanes/${key}/pause`, { reason })
}

export async function resumeLane(key: string): Promise<LaneState> {
  return apiPost<LaneState>(`/gateway/lanes/${key}/resume`)
}

export async function cancelCall(key: string, reqId: string): Promise<CallActionResponse> {
  return apiPost<CallActionResponse>(`/gateway/lanes/${key}/calls/${reqId}/cancel`, {})
}

export async function preemptCall(key: string, reqId: string): Promise<CallActionResponse> {
  return apiPost<CallActionResponse>(`/gateway/lanes/${key}/calls/${reqId}/preempt`, {})
}

export async function fetchModelCalls(filters?: {
  limit?: number
  offset?: number
  provider_key?: string
  status?: string
  since?: string
}): Promise<{ items: ModelCallLogItem[]; total: number }> {
  return apiGet<{ items: ModelCallLogItem[]; total: number }>('/model-calls', filters as Record<string, unknown>)
}

export async function fetchModelCallStats(since?: string): Promise<ModelCallStats> {
  return apiGet<ModelCallStats>('/model-calls/stats', since ? { since } : undefined)
}
