import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { apiGet, apiPatch, apiPost } from '@/api/client'

export interface ApiKeyInfo {
  id: string
  name: string
  key_prefix: string
  subject: string
  tenant_id: string
  scopes: string[]
  allowed_models: string[]
  allowed_agents: string[]
  allowed_workflows: string[]
  allowed_tasks: string[]
  allowed_tenants: string[]
  enabled: boolean
  expires_at: string | null
  last_used_at: string | null
  rpm_limit: number
  tpm_limit: number
  concurrent_limit: number
  token_budget: number
  budget_amount: number
  budget_period: string
  budget_policy: string
  spent_tokens: number
  spent_amount: number
  created_at: string
  updated_at: string
  revoked_at: string | null
  api_key?: string
}

export type ApiKeyPayload = Pick<ApiKeyInfo,
  | 'name' | 'subject' | 'scopes' | 'allowed_models' | 'allowed_agents'
  | 'allowed_workflows' | 'allowed_tasks' | 'allowed_tenants'
  | 'rpm_limit' | 'tpm_limit' | 'concurrent_limit' | 'token_budget'
  | 'budget_amount' | 'budget_period' | 'budget_policy'
> & { expires_at?: string | null }

export function useApiKeysQuery() {
  return useQuery({
    queryKey: ['api-keys'],
    queryFn: () => apiGet<{ items: ApiKeyInfo[]; total: number; scopes: string[] }>('/api-keys'),
  })
}

export function useCreateApiKeyMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (payload: Partial<ApiKeyPayload>) => apiPost<ApiKeyInfo>('/api-keys', payload),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['api-keys'] }),
  })
}

export function useUpdateApiKeyMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Partial<ApiKeyPayload> & { enabled?: boolean } }) =>
      apiPatch<ApiKeyInfo>(`/api-keys/${id}`, payload),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['api-keys'] }),
  })
}

export function useRevokeApiKeyMutation() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => apiPost<ApiKeyInfo>(`/api-keys/${id}/revoke`, {}),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['api-keys'] }),
  })
}
