/* Gateway composables */

import { useMutation, useQuery } from '@tanstack/vue-query'
import {
  cancelCall,
  fetchLanes,
  fetchModelCallStats,
  fetchModelCalls,
  pauseLane,
  preemptCall,
  resumeLane,
} from '@/api/gateway'
import type {
  CallActionResponse,
  LaneState,
  ModelCallLogItem,
  ModelCallStats,
} from '@/api/gateway'

export type { CallActionResponse, LaneState, ModelCallLogItem, ModelCallStats }

const LANE_REFRESH_MS = 3000
const CALLS_REFRESH_MS = 5000

export function useLanesQuery() {
  return useQuery<LaneState[]>({
    queryKey: ['gateway', 'lanes'],
    queryFn: fetchLanes,
    refetchInterval: LANE_REFRESH_MS,
    placeholderData: [],
  })
}

export function useModelCallsQuery(filters?: {
  limit?: number
  offset?: number
  provider_key?: string
  status?: string
}) {
  return useQuery<{ items: ModelCallLogItem[]; total: number }>({
    queryKey: ['model-calls', filters ?? {}],
    queryFn: () => fetchModelCalls(filters),
    refetchInterval: CALLS_REFRESH_MS,
    placeholderData: () => ({ items: [], total: 0 }),
  })
}

export function useModelCallStatsQuery(since?: string) {
  return useQuery<ModelCallStats>({
    queryKey: ['model-calls', 'stats', since ?? ''],
    queryFn: () => fetchModelCallStats(since),
    refetchInterval: CALLS_REFRESH_MS,
    placeholderData: () => ({
      total: 0,
      success: 0,
      error: 0,
      total_prompt_tokens: 0,
      total_completion_tokens: 0,
      avg_duration_ms: 0,
      avg_queue_wait_ms: 0,
      by_provider: {},
      by_op: {},
    }),
  })
}

export function usePauseLaneMutation() {
  return useMutation({
    mutationFn: ({ key, reason }: { key: string; reason?: string }) =>
      pauseLane(key, reason ?? 'maintenance'),
  })
}

export function useResumeLaneMutation() {
  return useMutation({
    mutationFn: (key: string) => resumeLane(key),
  })
}

export function useCancelCallMutation() {
  return useMutation({
    mutationFn: ({ key, reqId }: { key: string; reqId: string }) => cancelCall(key, reqId),
  })
}

export function usePreemptCallMutation() {
  return useMutation({
    mutationFn: ({ key, reqId }: { key: string; reqId: string }) => preemptCall(key, reqId),
  })
}
