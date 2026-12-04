/** Monitor 监控 API */

import { apiGet } from '@/api/client'

export interface MonitorAlert {
  level: 'info' | 'warning' | 'error'
  code: string
  message: string
  detail: string
}

export interface MonitorOverview {
  ts: string
  lanes: Array<{
    key: string
    in_flight: number
    waiting: number
    breaker_state: string
    paused: boolean
  }>
  stats: Record<string, unknown>
  running_tasks: Array<{
    task_id: string
    agent_id: string
    status: string
    tier: string
    priority: number
    started_at: string
  }>
  alerts: MonitorAlert[]
}

export async function fetchMonitorOverview(): Promise<MonitorOverview> {
  return apiGet<MonitorOverview>('/monitor/overview')
}

export async function fetchMonitorAlerts(): Promise<{ alerts: MonitorAlert[]; ts: string }> {
  return apiGet<{ alerts: MonitorAlert[]; ts: string }>('/monitor/alerts')
}
