import { useMutation, useQuery } from '@tanstack/vue-query'

import {
  createAgentConfig,
  deleteAgentConfig,
  listAgentConfigs,
  updateAgentConfig,
} from '@/api/agentConfigs'

export function useAgentConfigsQuery() {
  return useQuery({
    queryKey: ['agent-configs'],
    queryFn: listAgentConfigs,
    refetchInterval: 15_000,
    placeholderData: () => ({ items: [] }),
  })
}

export function useCreateAgentConfigMutation() {
  return useMutation({
    mutationFn: createAgentConfig,
  })
}

export function useDeleteAgentConfigMutation() {
  return useMutation({
    mutationFn: deleteAgentConfig,
  })
}

/** P1：编辑配置实例（params / tier / priority / timeout / enabled / name）。 */
export function useUpdateAgentConfigMutation() {
  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Parameters<typeof updateAgentConfig>[1] }) =>
      updateAgentConfig(id, payload),
  })
}
