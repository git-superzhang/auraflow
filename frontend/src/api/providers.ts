import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { apiDelete, apiGet, apiPatch, apiPost } from '@/api/client'
import type { ProviderInfo, ProvidersListResponse } from '@/api/types'

export interface ProviderPayload {
  key?: string
  name?: string
  type?: string
  base_url?: string
  api_key?: string | null
  enabled?: boolean
  timeout_s?: number
}

export interface ProviderTestResult {
  ok: boolean
  latency_ms: number
  model_count: number | null
  error: string | null
}

function invalidateProviders(queryClient: ReturnType<typeof useQueryClient>): void {
  void queryClient.invalidateQueries({ queryKey: ['providers'] })
  void queryClient.invalidateQueries({ queryKey: ['models'] })
}

export function useProvidersQuery() {
  return useQuery({
    queryKey: ['providers'],
    queryFn: () => apiGet<ProvidersListResponse>('/providers'),
    staleTime: 15_000,
  })
}

export function useCreateProviderMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: ProviderPayload) => apiPost<ProviderInfo>('/providers', payload),
    onSuccess: () => invalidateProviders(queryClient),
  })
}

export function useUpdateProviderMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ key, payload }: { key: string; payload: ProviderPayload }) =>
      apiPatch<ProviderInfo>(`/providers/${key}`, payload),
    onSuccess: () => invalidateProviders(queryClient),
  })
}

export function useDeleteProviderMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (key: string) => apiDelete<{ ok: boolean }>(`/providers/${key}`),
    onSuccess: () => invalidateProviders(queryClient),
  })
}

export function useTestProviderMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (key: string) => apiPost<ProviderTestResult>(`/providers/${key}/test`, {}),
    onSuccess: () => invalidateProviders(queryClient),
  })
}
