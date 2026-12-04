import { useQuery } from '@tanstack/vue-query'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

import { apiGet } from '@/api/client'
import type { AgentConfigItem } from '@/api/agentConfigs'
import type { AgentDetail, AgentSpec } from '@/api/types'

export function useAgentsQuery() {
  return useQuery({
    queryKey: ['agents'],
    queryFn: () => apiGet<{ items: AgentSpec[]; total: number }>('/agents'),
    staleTime: 30_000,
  })
}

export function useAgentQuery(name: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['agent', toValue(name)] as const),
    queryFn: () => apiGet<AgentDetail>(`/agents/${encodeURIComponent(String(toValue(name)))}`),
    enabled: computed(() => Boolean(toValue(name))),
    staleTime: 30_000,
  })
}

/** P8：某 Agent 的配置实例（GET /agents/{id}/configs 子资源）。 */
export function useAgentConfigsOfAgentQuery(name: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['agent-configs', 'agent', toValue(name)] as const),
    queryFn: () =>
      apiGet<{ items: AgentConfigItem[]; total: number }>(
        `/agents/${encodeURIComponent(String(toValue(name)))}/configs`,
      ),
    enabled: computed(() => Boolean(toValue(name))),
    staleTime: 15_000,
  })
}
