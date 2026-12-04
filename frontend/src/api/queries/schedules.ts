/** Schedule 周期调度 API 与查询（P1-3）。 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { apiDelete, apiGet, apiPatch, apiPost } from '@/api/client'
import type { ScheduleItem } from '@/api/types'

export interface SchedulePayload {
  // P10：agent_id 与 workflow_id 二选一
  agent_id?: string
  workflow_id?: string
  cron: string
  timezone?: string
  overlap_policy?: 'skip' | 'queue'
  enabled?: boolean
  tier?: string
  priority?: number
  timeout_s?: number
  config_key?: string | null
  input?: Record<string, unknown>
  window_start?: string | null
  window_end?: string | null
}

export function useSchedulesQuery() {
  return useQuery({
    queryKey: ['schedules'],
    queryFn: () => apiGet<{ items: ScheduleItem[] }>('/schedules'),
    refetchInterval: 15_000,
    placeholderData: () => ({ items: [] }),
  })
}

export function useCreateScheduleMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: SchedulePayload) => apiPost<ScheduleItem>('/schedules', payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['schedules'] })
    },
  })
}

export function useUpdateScheduleMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Partial<SchedulePayload> }) =>
      apiPatch<ScheduleItem>(`/schedules/${encodeURIComponent(id)}`, payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['schedules'] })
    },
  })
}

export function useDeleteScheduleMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => apiDelete(`/schedules/${encodeURIComponent(id)}`),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['schedules'] })
    },
  })
}

export function useRunScheduleNowMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) =>
      apiPost<{ schedule_id: string; status: string; task_id?: string }>(
        `/schedules/${encodeURIComponent(id)}/run-now`,
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['schedules'] })
      void queryClient.invalidateQueries({ queryKey: ['tasks'] })
    },
  })
}
