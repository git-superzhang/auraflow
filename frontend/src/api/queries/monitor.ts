import { useQuery } from '@tanstack/vue-query'

import { fetchMonitorAlerts, fetchMonitorOverview, type MonitorOverview } from '@/api/monitor'

export function useMonitorOverviewQuery() {
  return useQuery<MonitorOverview>({
    queryKey: ['monitor', 'overview'],
    queryFn: fetchMonitorOverview,
    refetchInterval: 5_000,
    placeholderData: () => ({
      ts: '',
      lanes: [],
      stats: {},
      running_tasks: [],
      alerts: [],
    }),
  })
}

export function useMonitorAlertsQuery() {
  return useQuery({
    queryKey: ['monitor', 'alerts'],
    queryFn: fetchMonitorAlerts,
    refetchInterval: 5_000,
    placeholderData: () => ({ alerts: [], ts: '' }),
  })
}
