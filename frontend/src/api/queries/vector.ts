/**
 * 向量层配置页 API 封装（P5）。
 * 依赖: @/api/client 的 REST helpers。
 * 关系: 仅被 VectorAdminView.vue 使用，路径对应 backend/app/api/routes/vector_admin.py。
 */
import { apiDelete, apiGet, apiPatch, apiPath, apiPost, apiPut } from '@/api/client'

export interface TaskInfo {
  task: string
  tenant: string
  label_set: string[]
  label_descriptions: Record<string, string>
  sim_th: number
  gap_th: number
  sample_count: number
  max_samples: number
  enabled: boolean
  last_recalc_at: string | null
  last_recalc_reason?: string | null
  conf_high?: number
  recheck_rate?: number
  quarantined?: number
  observing?: number
  sample_share?: number
  last_hit_at?: string | null
  params?: Record<string, string>
}

export interface RouteLogItem {
  id: string
  ts: string
  tenant: string
  task: string
  text_hash: string
  stage: string
  intent: string
  confidence: number
  top_sim: number
  gap: number
  sim_th: number
  gap_th: number
  /** 决策概率差（top1 - top2）：决策模型输出的各意图概率差距 */
  d1router_gap: number
  hit: boolean
  writeback: boolean
  writeback_reason?: string
  candidate_count?: number
  elapsed_ms: number
  source: string
  text?: string
  probabilities?: Record<string, number>
  trace?: Array<Record<string, any>>
  feedback?: 'correct' | 'misrouted' | null
  correct_label?: string | null
  feedback_at?: string | null
  vector_error?: string
}

export interface RouteMetricsOverview {
  total: number
  hit_rate: number
  misroute_rate: number
  p50_ms: number
  p95_ms: number
  errors: number
  writeback: number
}

export interface RouteMetricBucket {
  ts: string
  total: number
  hit: number
  by_stage: Record<string, number>
  p50_ms: number
  p95_ms: number
  errors: number
  misrouted: number
}

export interface RouteMetrics {
  range: string
  bucket: string
  since: string
  overview: RouteMetricsOverview
  previous: RouteMetricsOverview
  buckets: RouteMetricBucket[]
}

export interface RouteLogPage {
  items: RouteLogItem[]
  total: number
  limit: number
  offset: number
}

export interface SampleItem {
  id: string
  task: string
  text: string
  label: string
  status: string
  protected: boolean
  source: string
  hit_count: number
  last_hit_at: string | null
  created_at: string | null
  active_days: number
  consistency: number
  confirmations: number
  quarantine_reason: string | null
  weight: number
  supersedes: string[]
  suggested_label: string | null
  quarantined_at: string | null
}

export interface ParamItem {
  key: string
  value: string | number | boolean
  default: string
  source: string
  group: string
  label: string
  kind: string
  description: string
  minimum: number | null
  maximum: number | null
  step: number
  readonly: boolean
  deprecated: boolean
  advisory: boolean
}

export interface VectorStats {
  hit_rate: number
  hit_p50_ms: number
  saved_ms_vs_d1router: number
  quarantine_pending: number
  total_samples: number
  active: number
  quarantined: number
  tombstone: number
  source_counts: Record<string, number>
  trend: Record<string, { vector: number; d1router: number }>
  quarantine_recent: number
  auto_promoted: number
}

export interface SamplePage {
  items: SampleItem[]
  total: number
  limit: number
  offset: number
}

export interface BlacklistEntry {
  tenant: string
  task: string
  normalized: string
  label: string
}

export interface TaskHealth {
  task: string
  sample_count: number
  protected: number
  active: number
  quarantined: number
  sim_th: number
  gap_th: number
  last_recalc_at: string | null
}

export interface HealthResponse {
  tasks: TaskHealth[]
  total_samples: number
  sample_requests: number
  hit_rate: number
  avg_elapsed_ms: number
}

function query(params: Record<string, unknown>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value))
  }
  const suffix = search.toString()
  return suffix ? `?${suffix}` : ''
}

export const vectorApi = {
  listTasks: () => apiGet<TaskInfo[]>('/vector/tasks'),
  upsertTask: (body: {
    task: string
    tenant: string
    label_set: string[]
    label_descriptions?: Record<string, string>
    max_samples?: number
  }) => apiPost<TaskInfo>('/vector/tasks', body),
  toggleTask: (task: string, enabled: boolean) =>
    apiPatch<TaskInfo>(`/vector/tasks/${encodeURIComponent(task)}`, { enabled }),
  taskWindow: (task: string) =>
    apiGet<{
      task: string
      window_size: number
      window_capacity: number
      cold: boolean
      sim: { mean: number; std: number; p50: number; p95: number }
      gap: { mean: number; std: number; p50: number; p95: number }
      histogram: number[]
      params: Record<string, string>
      last_recalc_at: string | null
      last_recalc_reason: string | null
    }>(`/vector/tasks/${encodeURIComponent(task)}/window`),
  listLogs: (params: {
    tenant?: string
    task?: string
    stage?: string
    since?: string
    hit?: boolean
    q?: string
    limit?: number
    offset?: number
  }) => apiGet<RouteLogPage>('/vector/logs', params),
  logsExportUrl: (params: { tenant?: string; task?: string; stage?: string }) =>
    apiPath(`/vector/logs/export${query(params)}`),
  metrics: (params: { range: string; bucket?: string; task?: string }) =>
    apiGet<RouteMetrics>('/vector/metrics', params),
  feedback: (
    id: string,
    body: {
      feedback: 'correct' | 'misrouted' | 'none'
      correct_label?: string
      apply_override?: boolean
    },
  ) => apiPost<RouteLogItem>(`/vector/logs/${encodeURIComponent(id)}/feedback`, body),
  /** P1-5：重放日志；会重新执行路由，可能产生新的样本/日志。 */
  replay: (id: string) =>
    apiGet<import('@/api/types').RouteResult>(
      `/vector/logs/${encodeURIComponent(id)}/replay`,
    ),
  testRoute: (body: { tenant: string; task: string; state: string }) =>
    apiPost<import('@/api/types').RouteResult>('/vector/test', body),
  listSamples: (params: {
    task?: string
    status?: string
    source?: string
    protected?: boolean
    observing?: boolean
    q?: string
    limit?: number
    offset?: number
  }) => apiGet<SamplePage>('/vector/samples', params),
  tombstoneBatch: (body: { task: string; pattern: string }) =>
    apiPost<{ removed: number }>('/vector/samples/tombstone-batch', body),
  listQuarantine: (params: { task?: string }) =>
    apiGet<SampleItem[]>('/vector/quarantine', params),
  restoreQuarantine: (id: string, label?: string) =>
    apiPost<SampleItem>(`/vector/quarantine/${encodeURIComponent(id)}/restore`, label ? { label } : {}),
  tombstoneQuarantine: (id: string) =>
    apiPost<{ deleted: boolean }>(`/vector/quarantine/${encodeURIComponent(id)}/tombstone`, {}),
  blacklistQuarantine: (id: string) =>
    apiPost<BlacklistEntry>(`/vector/quarantine/${encodeURIComponent(id)}/blacklist`, {}),
  getParamsMeta: () =>
    apiGet<ParamItem[]>('/vector/params/meta'),
  getParams: (task?: string) => apiGet<ParamItem[]>('/vector/params', task ? { task } : {}),
  putParams: (values: Record<string, string | number | boolean>, task?: string) =>
    apiPut<ParamItem[]>('/vector/params', { values, task }),
  clearParams: (keys: string[], task?: string) =>
    apiPost<ParamItem[]>('/vector/params/clear', { keys, task }),
  getTaskParams: (task: string) => apiGet<ParamItem[]>(`/vector/params/${encodeURIComponent(task)}`),
  putTaskParams: (
    task: string,
    values: Record<string, string | number | boolean>,
  ) => apiPut<ParamItem[]>(`/vector/params/${encodeURIComponent(task)}`, { values }),
  applyOverride: (body: { task: string; tenant: string; text: string; label: string }) =>
    apiPost<{ ok: boolean; label: string }>('/vector/overrides', body),
  resetThreshold: (task?: string) =>
    apiPost<{ reset: string[] }>('/vector/admin/reset-threshold', task ? { task } : {}),
  rebuild: () => apiPost<{ indexed: number; backend: string }>('/vector/admin/rebuild', {}),
  flush: () => apiPost<{ flushed: boolean }>('/vector/admin/flush', {}),
  restoreBackend: () =>
    apiPost<{ ok: boolean; backend: string }>('/vector/admin/restore-backend', {}),
  stats: () => apiGet<VectorStats>('/vector/stats'),
  quarantineSample: (id: string, reason: string) =>
    apiPost<SampleItem>(`/vector/samples/${encodeURIComponent(id)}/quarantine`, { reason }),
  restoreSample: (id: string) =>
    apiPost<SampleItem>(`/vector/samples/${encodeURIComponent(id)}/restore`, {}),
  deleteSample: (id: string) =>
    apiDelete<{ deleted: boolean }>(`/vector/samples/${encodeURIComponent(id)}`),
  listBlacklist: () => apiGet<BlacklistEntry[]>('/vector/blacklist'),
  upsertBlacklist: (body: BlacklistEntry) => apiPut<BlacklistEntry>('/vector/blacklist', body),
  deleteBlacklist: (entry: BlacklistEntry) =>
    apiDelete<{ deleted: boolean }>(
      `/vector/blacklist${query({
        tenant: entry.tenant,
        task: entry.task,
        normalized: entry.normalized,
      })}`,
    ),
  health: () => apiGet<HealthResponse>('/vector/health'),
  reindex: () => apiPost<{ indexed: number; backend: string }>('/vector/reindex', {}),
}
