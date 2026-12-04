import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { apiDelete, apiGet, apiPatch, apiPost } from '@/api/client'
import type { ModelRole, RegisteredModelInfo, RegisteredModelsResponse } from '@/api/types'

export interface RegisteredModelPayload {
  key?: string
  provider_key?: string
  model_id?: string
  display_name?: string
  role?: ModelRole
  tags?: string[]
  enabled?: boolean
  context?: number | null
  params_b?: number | null
  quant?: string | null
  dim?: number | null
  capabilities?: string | null
  temperature?: number | null
  max_tokens?: number | null
  keep_alive?: string | null
  slot_type?: 'resident' | 'exclusive'
  provider_extra_json?: string | null
  input_cost_per_million?: number
  output_cost_per_million?: number
  notes?: string | null
  clear_fields?: string[]
}

export interface RegisteredModelTestResult {
  ok: boolean
  reason?: string
  dim?: number
  expected?: number
  error?: string
  latency_ms?: number
}

export interface CandidateModel {
  model_id: string
  display_name: string
}

function invalidateRegistry(queryClient: ReturnType<typeof useQueryClient>): void {
  void queryClient.invalidateQueries({ queryKey: ['model-registry'] })
  void queryClient.invalidateQueries({ queryKey: ['models'] })
}

export function useRegisteredModelsQuery(role?: string) {
  return useQuery({
    queryKey: ['model-registry', role ?? 'all'],
    queryFn: () => apiGet<RegisteredModelsResponse>('/model-registry', role ? { role } : undefined),
    staleTime: 15_000,
  })
}

export function useCreateRegisteredModelMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: RegisteredModelPayload) =>
      apiPost<RegisteredModelInfo>('/model-registry', payload),
    onSuccess: () => invalidateRegistry(queryClient),
  })
}

export function useUpdateRegisteredModelMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ key, payload }: { key: string; payload: RegisteredModelPayload }) =>
      apiPatch<RegisteredModelInfo>(`/model-registry/${key}`, payload),
    onSuccess: () => invalidateRegistry(queryClient),
  })
}

export function useDeleteRegisteredModelMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (key: string) => apiDelete<{ ok: boolean }>(`/model-registry/${key}`),
    onSuccess: () => invalidateRegistry(queryClient),
  })
}

export function useTestRegisteredModelMutation() {
  return useMutation({
    mutationFn: (key: string) =>
      apiPost<RegisteredModelTestResult>(`/model-registry/${key}/test`, {}),
  })
}

export function useImportCandidatesMutation() {
  return useMutation({
    mutationFn: (providerKey: string) =>
      apiPost<{ items: CandidateModel[]; total: number }>('/model-registry/import-candidates', {
        provider_key: providerKey,
      }),
  })
}
