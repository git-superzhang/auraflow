import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

import { apiDelete, apiGet, apiPatch, apiPost } from '@/api/client'

export interface WebhookEndpoint {
  id: string
  name: string
  url: string
  events: string[]
  enabled: boolean
  created_at: string
  updated_at: string
  /** 仅创建响应返回；列表与更新响应不含此字段。 */
  secret?: string
}

export interface WebhookDelivery {
  id: string
  endpoint_id: string
  event_id: string
  attempt: number
  status: 'pending' | 'succeeded' | 'failed' | 'dead' | string
  next_retry_at: string | null
  response_status: number | null
  last_error: string | null
  created_at: string
  updated_at: string
}

export interface WebhookEndpointPayload {
  name: string
  url: string
  events: string[]
  enabled: boolean
  /** 创建时可选；留空由后端生成。更新时仅在需要轮换 secret 时填写。 */
  secret?: string
}

function invalidateWebhooks(queryClient: ReturnType<typeof useQueryClient>): void {
  void queryClient.invalidateQueries({ queryKey: ['webhook-endpoints'] })
  void queryClient.invalidateQueries({ queryKey: ['webhook-deliveries'] })
}

export function useWebhookEndpointsQuery() {
  return useQuery({
    queryKey: ['webhook-endpoints'],
    queryFn: () => apiGet<{ items: WebhookEndpoint[]; total: number }>('/webhooks'),
    staleTime: 10_000,
  })
}

export function useWebhookDeliveriesQuery(endpointId: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['webhook-deliveries', toValue(endpointId) ?? 'all'] as const),
    queryFn: () => apiGet<{ items: WebhookDelivery[]; total: number }>(
      '/webhooks/deliveries',
      { endpoint_id: toValue(endpointId) ?? undefined, limit: 100 },
    ),
    refetchInterval: 5_000,
  })
}

export function useCreateWebhookMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: WebhookEndpointPayload) => apiPost<WebhookEndpoint>('/webhooks', payload),
    onSuccess: () => invalidateWebhooks(queryClient),
  })
}

export function useUpdateWebhookMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, payload }: {
      id: string
      payload: Partial<WebhookEndpointPayload>
    }) => apiPatch<WebhookEndpoint>(`/webhooks/${encodeURIComponent(id)}`, payload),
    onSuccess: () => invalidateWebhooks(queryClient),
  })
}

export function useReplayWebhookMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (deliveryId: string) =>
      apiPost<{ delivery_id: string; replayed: boolean }>(
        `/webhooks/deliveries/${encodeURIComponent(deliveryId)}/replay`,
        {},
      ),
    onSuccess: () => invalidateWebhooks(queryClient),
  })
}

export function useDeleteWebhookMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => apiDelete<{ ok: boolean }>(`/webhooks/${encodeURIComponent(id)}`),
    onSuccess: () => invalidateWebhooks(queryClient),
  })
}
