/**
 * 编排（workflows）查询与变更（P8）。
 * 写操作统一失效 ['workflows'] 与 ['workflow', id]（含其 runs 子键）。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

import type { WorkflowRunsResponse, WorkflowUpsertPayload } from '@/api/types'
import {
  cancelWorkflowRun,
  createWorkflow,
  deleteWorkflow,
  getWorkflow,
  listWorkflowRuns,
  listWorkflows,
  retryWorkflowRun,
  runWorkflow,
  updateWorkflow,
} from '@/api/workflows'

export interface WorkflowRunFilters {
  status?: string
  limit?: number
  offset?: number
}

export function useWorkflowsQuery() {
  return useQuery({
    queryKey: ['workflows'],
    queryFn: listWorkflows,
    refetchInterval: 15_000,
    placeholderData: () => ({ items: [], total: 0 }),
  })
}

export function useWorkflowQuery(id: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['workflow', toValue(id)] as const),
    queryFn: () => getWorkflow(String(toValue(id))),
    enabled: computed(() => Boolean(toValue(id))),
    staleTime: 10_000,
  })
}

/**
 * 运行历史。`poll` 为真且存在 running 的 run 时按 3s 轮询（docs/02-架构/前端架构.md §8）。
 */
export function useWorkflowRunsQuery(
  id: MaybeRefOrGetter<string | null>,
  poll: MaybeRefOrGetter<boolean> = false,
  filters: MaybeRefOrGetter<WorkflowRunFilters> = () => ({ limit: 50 }),
) {
  return useQuery({
    queryKey: computed(
      () => ['workflow', toValue(id), 'runs', toValue(filters)] as const,
    ),
    queryFn: () => listWorkflowRuns(String(toValue(id)), toValue(filters)),
    enabled: computed(() => Boolean(toValue(id))),
    refetchInterval: (query: { state: { data?: WorkflowRunsResponse } }) => {
      if (!toValue(poll)) return false
      const items = query.state.data?.items ?? []
      return items.some((run) => run.status === 'running') ? 3_000 : false
    },
    placeholderData: () => ({ items: [], tasks: [] }),
  })
}

export function useCreateWorkflowMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: WorkflowUpsertPayload) => createWorkflow(payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['workflows'] })
    },
  })
}

export function useUpdateWorkflowMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: WorkflowUpsertPayload }) =>
      updateWorkflow(id, payload),
    onSuccess: (_result, { id }) => {
      void queryClient.invalidateQueries({ queryKey: ['workflows'] })
      void queryClient.invalidateQueries({ queryKey: ['workflow', id] })
    },
  })
}

export function useDeleteWorkflowMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => deleteWorkflow(id),
    onSuccess: (_result, id) => {
      void queryClient.invalidateQueries({ queryKey: ['workflows'] })
      void queryClient.invalidateQueries({ queryKey: ['workflow', id] })
    },
  })
}

export function useRunWorkflowMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, input }: { id: string; input: Record<string, unknown> }) =>
      runWorkflow(id, input),
    onSuccess: (_result, { id }) => {
      void queryClient.invalidateQueries({ queryKey: ['workflow', id] })
      void queryClient.invalidateQueries({ queryKey: ['tasks'] })
    },
  })
}

/* ---------------- P1-6：取消 / 失败步重试 ---------------- */

export function useCancelWorkflowRunMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (runId: string) => cancelWorkflowRun(runId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['workflow'] })
      void queryClient.invalidateQueries({ queryKey: ['tasks'] })
    },
  })
}

export function useRetryWorkflowRunMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (runId: string) => retryWorkflowRun(runId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['workflow'] })
      void queryClient.invalidateQueries({ queryKey: ['tasks'] })
    },
  })
}
