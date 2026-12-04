/**
 * 路由评测 API 封装（backend/app/api/routes/router_evaluation.py，19 个端点）。
 * 依赖: @/api/client 的 REST helpers。
 * 关系: 仅被 RouterEvaluationPanel.vue 使用。
 */
import { apiGet, apiPost, apiUpload } from '@/api/client'

// ============= 类型定义 =============

export interface EvalSample {
  id: string
  input: string
  expected_label: string
  tags: string[]
  source: string
}

export interface EvalSet {
  id: string
  name: string
  task: string
  sample_count: number
  source: string
  created_at: string
}

export interface EvalRunResultItem {
  sample_id: string
  input: string
  expected: string
  actual: string
  model: string
  source: string
  confidence: number
}

export interface EvalMetrics {
  sample_count: number
  accuracy?: number
  macro_f1?: number
  f1_by_label?: Record<string, number>
  misroute_rate?: number
  search_miss_rate?: number
  false_search_rate?: number
  p50_ms?: number
  p95_ms?: number
  config_version?: number
  config_snapshot?: Record<string, unknown>
  error?: string
}

export interface EvalRun {
  id: string
  set_id: string
  config_version_id: string | null
  status: 'running' | 'completed' | 'failed'
  metrics: EvalMetrics
  results: EvalRunResultItem[]
  error?: string
  created_at: string
  finished_at: string | null
}

export interface ConfigVersion {
  id: string
  version: number
  snapshot: Record<string, unknown>
  diff: Record<string, unknown>
  operator: string
  source: string
  action?: string
  target_version?: number
  rolled_back_to?: number
  created_at: string
}

export interface RolloutRule {
  id: string
  task: string
  mode: 'stable' | 'shadow' | 'percentage'
  candidate_version: number | null
  percentage: number
  updated_at: string
}

export interface ShadowLog {
  id: string
  task: string
  request_hash: string
  candidate_version: number
  stable_result: Record<string, unknown>
  candidate_result: Record<string, unknown>
  created_at: string
}

// ============= API 方法 =============

const BASE = '/router-evaluation'

export const routerEvalApi = {
  // ---- 评测集 sets ----

  listSets(): Promise<{ items: EvalSet[] }> {
    return apiGet(`${BASE}/sets`)
  },

  createSet(data: {
    name: string
    task?: string
    samples?: Array<{ input: string; expected_label: string; tags?: string[] }>
  }): Promise<{ id: string; sample_count: number }> {
    return apiPost(`${BASE}/sets`, data)
  },

  /** 上传 CSV/JSON 文件导入评测集 */
  async importSet(
    file: File,
    opts: { task?: string; name?: string; set_id?: string },
  ): Promise<EvalSet & { imported_count: number }> {
    const form = new FormData()
    form.append('file', file)
    if (opts.task) form.append('task', opts.task)
    if (opts.name) form.append('name', opts.name)
    if (opts.set_id) form.append('set_id', opts.set_id)
    return apiUpload(`${BASE}/sets/import`, form)
  },

  getSet(setId: string): Promise<EvalSet> {
    return apiGet(`${BASE}/sets/${encodeURIComponent(setId)}`)
  },

  listSamples(setId: string, limit = 500): Promise<{ items: EvalSample[]; total: number }> {
    return apiGet(`${BASE}/sets/${encodeURIComponent(setId)}/samples`, { limit })
  },

  addSample(
    setId: string,
    data: { input: string; expected_label: string; tags?: string[] },
  ): Promise<{ id: string; sample_id: string; set_id: string; added: number; sample_count: number }> {
    return apiPost(`${BASE}/sets/${encodeURIComponent(setId)}/samples`, data)
  },

  addBadcase(data: {
    set_id?: string
    input?: string
    expected_label?: string
    correct_label?: string
    task?: string
    route_log_id?: string
    reason?: string
    tags?: string[]
  }): Promise<{ id: string; sample_id: string; set_id: string; source: string; sample_count: number }> {
    return apiPost(`${BASE}/badcases`, data)
  },

  // ---- 评测运行 runs ----

  executeEvaluation(
    setId: string,
    configVersion?: number | string,
  ): Promise<EvalRun> {
    const params = configVersion ? { body: { config_version: configVersion } } : {}
    return apiPost(`${BASE}/runs/${encodeURIComponent(setId)}`, params.body ?? {}, {
      params: configVersion ? { config_version: String(configVersion) } : undefined,
    } as any)
  },

  listRuns(setId?: string, limit = 100): Promise<{ items: EvalRun[] }> {
    return apiGet(`${BASE}/runs`, { set_id: setId, limit })
  },

  getRun(runId: string): Promise<EvalRun> {
    return apiGet(`${BASE}/runs/${encodeURIComponent(runId)}`)
  },

  getRunMetrics(runId: string): Promise<{ run_id: string; status: string; metrics: EvalMetrics; error?: string }> {
    return apiGet(`${BASE}/runs/${encodeURIComponent(runId)}/metrics`)
  },

  // ---- 配置版本 versions ----

  listVersions(): Promise<{ items: ConfigVersion[] }> {
    return apiGet(`${BASE}/versions`)
  },

  createVersion(data?: { snapshot?: Record<string, unknown>; operator?: string; source?: string }): Promise<ConfigVersion> {
    return apiPost(`${BASE}/versions`, data ?? {})
  },

  getVersion(ref: string | number): Promise<ConfigVersion> {
    return apiGet(`${BASE}/versions/${encodeURIComponent(String(ref))}`)
  },

  applyVersion(
    ref: string | number,
    data?: { operator?: string; task?: string },
  ): Promise<ConfigVersion & { applied_version: number; current: Record<string, unknown> }> {
    return apiPost(`${BASE}/versions/${encodeURIComponent(String(ref))}/apply`, data ?? {})
  },

  rollbackVersion(
    ref: string | number,
    data?: { operator?: string; task?: string; stop_rollout?: boolean },
  ): Promise<ConfigVersion & { rolled_back_to: number; rollout_rules_reset: number; current: Record<string, unknown> }> {
    return apiPost(`${BASE}/versions/${encodeURIComponent(String(ref))}/rollback`, data ?? {})
  },

  // ---- 灰度/影子 rollout ----

  getRollout(task?: string): Promise<RolloutRule | { items: RolloutRule[] }> {
    return apiGet(`${BASE}/rollout`, { task } as any)
  },

  setRollout(data: {
    task: string
    mode: 'stable' | 'shadow' | 'percentage'
    candidate_version?: number | null
    percentage?: number
  }): Promise<RolloutRule> {
    return apiPost(`${BASE}/rollout`, data)
  },

  listShadowLogs(task?: string, limit = 50): Promise<{ items: ShadowLog[] }> {
    return apiGet(`${BASE}/shadow-logs`, { task, limit })
  },
}

// ============= TanStack Query hooks =============

import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

/** 评测集列表 */
export function useEvalSetsQuery() {
  return useQuery({
    queryKey: ['eval-sets'],
    queryFn: () => routerEvalApi.listSets(),
    staleTime: 15000,
  })
}

/** 单个评测集详情 */
export function useEvalSetQuery(setId: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['eval-set', toValue(setId)]),
    queryFn: () => routerEvalApi.getSet(toValue(setId) as string),
    enabled: () => !!toValue(setId),
    staleTime: 15000,
  })
}

/** 评测集样本列表 */
export function useEvalSamplesQuery(setId: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['eval-samples', toValue(setId)]),
    queryFn: () => routerEvalApi.listSamples(toValue(setId) as string),
    enabled: () => !!toValue(setId),
    staleTime: 15000,
  })
}

/** 评测运行列表 */
export function useEvalRunsQuery(setId?: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['eval-runs', toValue(setId)]),
    queryFn: () => routerEvalApi.listRuns(toValue(setId) ?? undefined),
    staleTime: 15000,
  })
}

/** 单次评测运行详情 */
export function useEvalRunQuery(runId: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['eval-run', toValue(runId)]),
    queryFn: () => routerEvalApi.getRun(toValue(runId) as string),
    enabled: () => !!toValue(runId),
    staleTime: 15000,
  })
}

/** 配置版本列表 */
export function useConfigVersionsQuery() {
  return useQuery({
    queryKey: ['eval-versions'],
    queryFn: () => routerEvalApi.listVersions(),
    staleTime: 30000,
  })
}

/** 灰度规则 */
export function useRolloutQuery(task?: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['eval-rollout', toValue(task)]),
    queryFn: () => routerEvalApi.getRollout(toValue(task) ?? undefined),
    staleTime: 15000,
  })
}

/** 创建评测集 */
export function useCreateEvalSetMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: routerEvalApi.createSet,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['eval-sets'] })
    },
  })
}

/** 导入评测集 */
export function useImportEvalSetMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ file, opts }: { file: File; opts?: { task?: string; name?: string; set_id?: string } }) =>
      routerEvalApi.importSet(file, opts ?? {}),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['eval-sets'] })
    },
  })
}

/** 执行评测 */
export function useExecuteEvalMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ setId, configVersion }: { setId: string; configVersion?: number | string }) =>
      routerEvalApi.executeEvaluation(setId, configVersion),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['eval-runs'] })
    },
  })
}

/** 保存配置版本快照 */
export function useCreateVersionMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: routerEvalApi.createVersion,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['eval-versions'] })
    },
  })
}

/** 应用配置版本 */
export function useApplyVersionMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ ref, data }: { ref: string | number; data?: { operator?: string; task?: string } }) =>
      routerEvalApi.applyVersion(ref, data),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['eval-versions'] })
    },
  })
}

/** 回滚配置版本 */
export function useRollbackVersionMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ ref, data }: { ref: string | number; data?: { operator?: string; task?: string; stop_rollout?: boolean } }) =>
      routerEvalApi.rollbackVersion(ref, data),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['eval-versions'] })
    },
  })
}

/** 设置灰度规则 */
export function useSetRolloutMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: routerEvalApi.setRollout,
    onSuccess: (_, vars) => {
      void client.invalidateQueries({ queryKey: ['eval-rollout', vars.task] })
    },
  })
}
