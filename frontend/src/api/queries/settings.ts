import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { apiGet, apiPost, apiPut } from '@/api/client'
import type { RuntimeSettingsPayload, SettingsResponse } from '@/api/types'

export function useSettingsQuery() {
  return useQuery({
    queryKey: ['settings'],
    queryFn: () => apiGet<SettingsResponse>('/settings'),
    staleTime: 10_000,
  })
}

export function useUpdateSettingsMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (args: { payload: RuntimeSettingsPayload; confirm_reembed?: boolean }) => {
      const params = args.confirm_reembed ? '?confirm_reembed=1' : ''
      return apiPut<SettingsResponse>(`/settings${params}`, args.payload)
    },
    onSuccess: (data) => {
      queryClient.setQueryData(['settings'], data)
    },
  })
}

export function useResetSettingsMutation() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => apiPost<SettingsResponse>('/settings/reset', {}),
    onSuccess: (data) => {
      queryClient.setQueryData(['settings'], data)
    },
  })
}
