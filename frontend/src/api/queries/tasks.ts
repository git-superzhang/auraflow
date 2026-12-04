import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

import {
  apiDelete,
  apiDownload,
  apiGet,
  apiPatch,
  apiPost,
  newIdempotencyKey,
} from '@/api/client'
import type {
  ArtifactDetail,
  ArtifactItem,
  BatchItemsResponse,
  Paginated,
  TaskDetail,
  TaskJumpResponse,
  TaskPriorityResponse,
  TaskQueueResponse,
  TaskSummary,
} from '@/api/types'

export interface TaskFilters {
  status?: string
  agent_id?: string
  tier?: string
  schedule_id?: string
  limit?: number
  offset?: number
}

export interface TaskCreatePayload {
  /** agent_id 与 workflow_id 二选一 */
  agent_id?: string
  workflow_id?: string
  input: Record<string, unknown>
  tier?: 'interactive' | 'background' | 'scheduled'
  scheduled_at?: string
  timeout_s?: number
  priority?: number
  config_id?: string
}

function cleanParams(filters: TaskFilters): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  if (filters.status) params.status = filters.status
  if (filters.agent_id) params.agent_id = filters.agent_id
  if (filters.tier) params.tier = filters.tier
  if (filters.schedule_id) params.schedule_id = filters.schedule_id
  params.limit = filters.limit ?? 20
  params.offset = filters.offset ?? 0
  return params
}

export function useTasksQuery(filters: MaybeRefOrGetter<TaskFilters>) {
  return useQuery({
    queryKey: computed(() => ['tasks', toValue(filters)] as const),
    queryFn: () => apiGet<Paginated<TaskSummary>>('/tasks', cleanParams(toValue(filters))),
    // docs/02-架构/前端架构.md §8：任务列表 3s 轮询
    refetchInterval: 3_000,
  })
}

export function useTaskQuery(taskId: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['task', toValue(taskId)] as const),
    queryFn: () => apiGet<TaskDetail>(`/tasks/${encodeURIComponent(String(toValue(taskId)))}`),
    enabled: computed(() => Boolean(toValue(taskId))),
    refetchInterval: 3_000,
  })
}

/* ---------------- P8：队列可视化 + 插队 / 优先级 ---------------- */

/** GET /tasks/queue：内存队列有序快照（位次 / tier / 优先级 / 已等待秒数）。 */
export async function queueSnapshot(): Promise<TaskQueueResponse> {
  return apiGet<TaskQueueResponse>('/tasks/queue')
}

/** POST /tasks/{id}/jump：排队任务提升到同 tier 队首（仅 queued 可插队）。 */
export async function jumpTask(taskId: string): Promise<TaskJumpResponse> {
  return apiPost<TaskJumpResponse>(`/tasks/${encodeURIComponent(taskId)}/jump`)
}

/** PATCH /tasks/{id}：调整优先级并重排队列。 */
export async function updateTaskPriority(
  taskId: string,
  priority: number,
): Promise<TaskPriorityResponse> {
  return apiPatch<TaskPriorityResponse>(`/tasks/${encodeURIComponent(taskId)}`, { priority })
}

/** DELETE /tasks/{id}：删除终态任务并清理全部关联数据。 */
export async function deleteTask(
  taskId: string,
): Promise<{ task_id: string; deleted: boolean; runs: number; artifacts: number }> {
  return apiDelete(`/tasks/${encodeURIComponent(taskId)}`)
}

/** 队列快照 5s 轮询（docs/02-架构/前端架构.md §8：可视化监控）。 */
export function useTaskQueueQuery(enabled: MaybeRefOrGetter<boolean> = true) {
  return useQuery({
    queryKey: ['tasks', 'queue'],
    queryFn: queueSnapshot,
    enabled: computed(() => Boolean(toValue(enabled))),
    refetchInterval: 5_000,
    placeholderData: () => ({ items: [], total: 0 }),
  })
}

/* ---------------- P1：取消 / 恢复 ---------------- */

/** POST /tasks/{id}/cancel：向运行中任务发送取消信号。 */
export async function cancelTask(
  taskId: string,
): Promise<{ task_id: string; cancel_requested: boolean }> {
  return apiPost(`/tasks/${encodeURIComponent(taskId)}/cancel`)
}

/** POST /tasks/{id}/runs/{runId}/resume：对上次失败/取消的 Run 创建一个恢复 Run。 */
export async function resumeRun(
  taskId: string,
  runId: string,
): Promise<{ run_id: string; status: string }> {
  return apiPost(`/tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/resume`)
}

/* ---------------- P1：创建任务 ---------------- */

/** POST /tasks：自动生成 Idempotency-Key，成功后失效任务列表与队列。 */
export function useCreateTaskMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: TaskCreatePayload) =>
      apiPost<TaskSummary>('/tasks', payload, {
        idempotencyKey: newIdempotencyKey(),
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['tasks'] })
    },
  })
}

/* ---------------- P1：产物 ---------------- */

export function useTaskArtifactsQuery(
  taskId: MaybeRefOrGetter<string | null>,
  enabled: MaybeRefOrGetter<boolean> = true,
) {
  return useQuery({
    queryKey: computed(() => ['task', toValue(taskId), 'artifacts'] as const),
    queryFn: () =>
      apiGet<{ items: ArtifactItem[]; total: number }>(
        `/tasks/${encodeURIComponent(String(toValue(taskId)))}/artifacts`,
      ),
    enabled: computed(() => Boolean(toValue(taskId)) && Boolean(toValue(enabled))),
    placeholderData: () => ({ items: [], total: 0 }),
  })
}

export async function getArtifactPreview(artifactId: string): Promise<ArtifactDetail> {
  return apiGet<ArtifactDetail>(`/artifacts/${encodeURIComponent(artifactId)}`, {
    preview: true,
  })
}

export async function downloadArtifact(artifact: ArtifactItem): Promise<void> {
  const ext = artifact.kind === 'batch_output' ? '.json' : artifact.kind === 'batch_report' ? '.md' : '.bin'
  await apiDownload(
    `/artifacts/${encodeURIComponent(artifact.artifact_id)}/download`,
    `${artifact.kind}_${artifact.artifact_id.slice(0, 8)}${ext}`,
  )
}

/* ---------------- P1：批处理台账 ---------------- */

export function useBatchItemsQuery(
  taskId: MaybeRefOrGetter<string | null>,
  status: MaybeRefOrGetter<string>,
  offset: MaybeRefOrGetter<number>,
  enabled: MaybeRefOrGetter<boolean> = true,
) {
  return useQuery({
    queryKey: computed(
      () => ['task', toValue(taskId), 'batch-items', toValue(status), toValue(offset)] as const,
    ),
    queryFn: () =>
      apiGet<BatchItemsResponse>(
        `/tasks/${encodeURIComponent(String(toValue(taskId)))}/batch-items`,
        {
          status: toValue(status) || undefined,
          limit: 50,
          offset: toValue(offset),
        },
      ),
    enabled: computed(() => Boolean(toValue(taskId)) && Boolean(toValue(enabled))),
    refetchInterval: 3_000,
    placeholderData: () => ({
      items: [],
      total: 0,
      limit: 50,
      offset: 0,
      summary: { pending: 0, done: 0, failed: 0, skipped: 0, total: 0 },
    }),
  })
}

export function useRetryBatchMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ taskId, itemKey }: { taskId: string; itemKey?: string }) => {
      const suffix = itemKey
        ? `/batch-items/${encodeURIComponent(itemKey)}/retry`
        : '/batch-items/retry-failed'
      return apiPost(`/tasks/${encodeURIComponent(taskId)}${suffix}`)
    },
    onSuccess: (_result, { taskId }) => {
      void queryClient.invalidateQueries({ queryKey: ['task', taskId] })
      void queryClient.invalidateQueries({ queryKey: ['tasks'] })
    },
  })
}
