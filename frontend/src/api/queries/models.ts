import { useMutation, useQuery } from '@tanstack/vue-query'

import { apiGet, apiPost } from '@/api/client'
import type { ModelsListResponse, SystemHealth } from '@/api/types'

export function useModelsQuery() {
  return useQuery({
    queryKey: ['models'],
    queryFn: () => apiGet<ModelsListResponse>('/models'),
    staleTime: 30_000,
    refetchInterval: 30_000,
  })
}

export function useSystemHealthQuery() {
  return useQuery({
    queryKey: ['system-health'],
    queryFn: () => apiGet<SystemHealth>('/system/health'),
    refetchInterval: 15_000,
  })
}

export function useModelLoadMutation() {
  return useMutation({
    mutationFn: (profileKey: string) => apiPost<{ ok: boolean }>(`/models/${profileKey}/load`, {}),
  })
}

export function useModelUnloadMutation() {
  return useMutation({
    mutationFn: (profileKey: string) => apiPost<{ ok: boolean }>(`/models/${profileKey}/unload`, {}),
  })
}
