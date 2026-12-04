import { useMutation, useQuery } from '@tanstack/vue-query'

import {
  createPrompt,
  deletePrompt,
  getPrompt,
  listPrompts,
  updatePrompt,
  type PromptCreatePayload,
} from '@/api/prompts'
import { computed, toValue, type MaybeRefOrGetter } from 'vue'

export function usePromptsQuery(agentId?: MaybeRefOrGetter<string | undefined>) {
  return useQuery({
    queryKey: computed(() => ['prompts', toValue(agentId) ?? 'all'] as const),
    queryFn: () => listPrompts(toValue(agentId)),
    refetchInterval: 15_000,
    placeholderData: () => ({ items: [] }),
  })
}

export function usePromptQuery(id: MaybeRefOrGetter<string | null>) {
  return useQuery({
    queryKey: computed(() => ['prompt', toValue(id)] as const),
    queryFn: () => getPrompt(String(toValue(id))),
    enabled: computed(() => Boolean(toValue(id))),
    staleTime: 30_000,
  })
}

export function useCreatePromptMutation() {
  return useMutation({
    mutationFn: (payload: PromptCreatePayload) => createPrompt(payload),
  })
}

export function useUpdatePromptMutation() {
  return useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: PromptCreatePayload }) => updatePrompt(id, payload),
  })
}

export function useDeletePromptMutation() {
  return useMutation({
    mutationFn: (id: string) => deletePrompt(id),
  })
}
