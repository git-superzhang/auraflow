<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'

import { useLanesQuery, useModelCallStatsQuery } from '@/api/queries/gateway'
import { useMonitorOverviewQuery } from '@/api/queries/monitor'
import { useAgentsQuery } from '@/api/queries/agents'
import { useTasksQuery, useTaskQueueQuery } from '@/api/queries/tasks'
import AppIcon from '@/components/AppIcon.vue'

const monitorQuery = useMonitorOverviewQuery()
const lanesQuery = useLanesQuery()
const statsQuery = useModelCallStatsQuery()
const agentsQuery = useAgentsQuery()
const runningTasksQuery = useTasksQuery({ status: 'running', limit: 8 })
const recentTasksQuery = useTasksQuery({ limit: 10 })

// P8-D2：任务队列有序快照（位次 / 层级 / 已等待）
const queueQuery = useTaskQueueQuery(true)
const queueItems = computed(() => (queueQuery.data.value?.items ?? []).slice(0, 10))

const agents = computed(() => agentsQuery.data.value?.items ?? [])

// 后端 monitor API 优先；失败时 fallback 到本地 gateway 接口聚合
const overview = computed(() => monitorQuery.data.value)

const alerts = computed(() => {
  // 优先用后端 monitor 服务的告警
  if (overview.value?.alerts?.length) return overview.value.alerts
  // fallback：从 gateway Lane 快照本地计算
  const items: Array<{ level: string; code: string; message: string; detail: string }> = []
  const lanes = lanesQuery.data.value ?? []
  for (const lane of lanes) {
    if (lane.breaker_state === 'open') items.push({ level: 'error', code: 'lane_breaker_open', message: `Lane ${lane.key} 熔断中`, detail: '连续 5 次失败或窗口失败率 ≥ 80%' })
    else if (lane.breaker_state === 'half_open') items.push({ level: 'warning', code: 'lane_breaker_half_open', message: `Lane ${lane.key} 半开探测`, detail: '即将恢复' })
    if (lane.waiting >= 50) items.push({ level: 'warning', code: 'lane_queue_backlog', message: `Lane ${lane.key} 排队积压 ${lane.waiting}`, detail: `预计等待 ${Math.round(lane.estimated_wait_s)}s` })
    if (lane.interactive_pending && lane.waiting > 0) items.push({ level: 'info', code: 'interactive_blocked', message: `Lane ${lane.key} 交互请求被阻塞`, detail: '批处理优先级低' })
    if (lane.paused) items.push({ level: 'warning', code: 'lane_paused', message: `Lane ${lane.key} 已暂停`, detail: lane.paused_reason || '' })
  }
  const stats = statsQuery.data.value
  const total = stats?.total ?? 0
  const error = stats?.error ?? 0
  if (total >= 20 && error / total > 0.1) items.push({ level: 'error', code: 'high_error_rate', message: `失败率 ${(error / total * 100).toFixed(1)}%`, detail: `${error}/${total} 失败` })
  const avgQueue = stats?.avg_queue_wait_ms ?? 0
  if (avgQueue > 30000) items.push({ level: 'warning', code: 'high_queue_wait', message: `平均排队 ${(avgQueue / 1000).toFixed(1)}s`, detail: '目标 < 10s' })
  return items
})

const activeBreakers = computed(() => {
  if (overview.value?.lanes) return overview.value.lanes.filter((l) => l.breaker_state !== 'closed').length
  return (lanesQuery.data.value ?? []).filter((l) => l.breaker_state !== 'closed').length
})
const totalInFlight = computed(() => {
  if (overview.value?.lanes) return overview.value.lanes.reduce((s, l) => s + l.in_flight, 0)
  return (lanesQuery.data.value ?? []).reduce((s, l) => s + l.in_flight, 0)
})
const totalWaiting = computed(() => {
  if (overview.value?.lanes) return overview.value.lanes.reduce((s, l) => s + l.waiting, 0)
  return (lanesQuery.data.value ?? []).reduce((s, l) => s + l.waiting, 0)
})

const stats = computed(() => overview.value?.stats as Record<string, unknown> | undefined ?? statsQuery.data.value)
const statsTotal = computed(() => Number(stats.value?.total ?? 0))
const statsSuccess = computed(() => Number(stats.value?.success ?? 0))
const statsAvgQueue = computed(() => Number(stats.value?.avg_queue_wait_ms ?? 0))

const runningTasks = computed(() => overview.value?.running_tasks ?? runningTasksQuery.data.value?.items ?? [])
const recentTasks = computed(() => recentTasksQuery.data.value?.items ?? [])

// 告警等级计数
const alertCounts = computed(() => ({
  error: alerts.value.filter((a) => a.level === 'error').length,
  warning: alerts.value.filter((a) => a.level === 'warning').length,
  info: alerts.value.filter((a) => a.level === 'info').length,
}))

function statusLabel(s: string): string {
  const m: Record<string, string> = {
    queued: '排队中', running: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消', created: '待启动',
  }
  return m[s] ?? s
}
function statusBadge(s: string): string {
  const m: Record<string, string> = {
    queued: 'bg-slate-100 text-slate-700', running: 'bg-indigo-50 text-indigo-700', completed: 'bg-emerald-50 text-emerald-700',
    failed: 'bg-rose-50 text-rose-700', cancelled: 'bg-amber-50 text-amber-700', created: 'bg-slate-50 text-slate-500',
  }
  return m[s] ?? 'bg-slate-100 text-slate-700'
}

onMounted(() => { void monitorQuery.refetch() })
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="mx-auto w-full max-w-7xl px-4 py-6 md:px-8">
      <!-- 顶部 KPI -->
      <div class="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <!-- Agent -->
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <div class="flex items-center gap-2">
            <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-600"><AppIcon name="agents" :size="16" /></div>
            <p class="text-xs font-medium uppercase tracking-wide text-slate-500">已注册 Agent</p>
          </div>
          <p class="mt-3 text-2xl font-semibold text-slate-900">{{ agents.length }}</p>
          <p class="mt-0.5 text-xs text-slate-500">
            {{ agents.filter((a) => a.resource_class === 'model').length }} model ·
            {{ agents.filter((a) => a.resource_class === 'io').length }} io ·
            {{ agents.filter((a) => a.resource_class === 'cpu').length }} cpu
          </p>
        </div>

        <!-- 运行中 -->
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <div class="flex items-center gap-2">
            <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-100 text-emerald-600"><AppIcon name="tasks" :size="16" /></div>
            <p class="text-xs font-medium uppercase tracking-wide text-slate-500">运行中任务</p>
          </div>
          <p class="mt-3 text-2xl font-semibold text-slate-900">
            {{ runningTasks.filter((t) => t.status === 'running').length }}
          </p>
          <p class="mt-0.5 text-xs text-slate-500">
            model {{ totalInFlight }} · io/cpu 槽独立
          </p>
        </div>

        <!-- Lane -->
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <div class="flex items-center gap-2">
            <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-violet-100 text-violet-600"><AppIcon name="gateway" :size="16" /></div>
            <p class="text-xs font-medium uppercase tracking-wide text-slate-500">Provider Lane</p>
          </div>
          <p class="mt-3 text-2xl font-semibold" :class="activeBreakers > 0 ? 'text-amber-600' : 'text-slate-900'">
            {{ (overview?.lanes.length || 0) + (lanesQuery.data.value?.length || 0) - (overview?.lanes.length ? 0 : 0) }}
            <template v-if="activeBreakers > 0">
              <span class="ml-1 text-sm text-amber-600">{{ activeBreakers }} 告警</span>
            </template>
          </p>
          <p class="mt-0.5 text-xs text-slate-500">
            在途 {{ totalInFlight }} · 等待 {{ totalWaiting }}
          </p>
        </div>

        <!-- 调用统计 -->
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <div class="flex items-center gap-2">
            <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-100 text-slate-600"><AppIcon name="sparkles" :size="16" /></div>
            <p class="text-xs font-medium uppercase tracking-wide text-slate-500">窗口调用</p>
          </div>
          <p class="mt-3 text-2xl font-semibold text-slate-900">{{ statsTotal.toLocaleString() }}</p>
          <p class="mt-0.5 text-xs text-slate-500">
            成功率 {{ statsTotal === 0 ? '—' : ((statsSuccess / statsTotal) * 100).toFixed(1) }}%
            · 平均 {{ statsAvgQueue > 0 ? (statsAvgQueue / 1000).toFixed(1) + 's 排队' : '直接' }}
          </p>
        </div>
      </div>

      <div class="grid gap-4 lg:grid-cols-3">
        <!-- 运行中任务 -->
        <div class="lg:col-span-2">
          <div class="mb-3 flex items-center justify-between">
            <h3 class="text-sm font-semibold text-slate-800">运行中 / 最近任务</h3>
            <RouterLink to="/tasks" class="text-xs text-indigo-600 hover:underline">查看全部 →</RouterLink>
          </div>
          <div class="overflow-hidden rounded-xl border border-slate-200 bg-white">
            <table class="w-full text-sm">
              <thead class="bg-slate-50 text-left text-[11px] font-medium uppercase tracking-wide text-slate-500">
                <tr>
                  <th class="px-4 py-2.5">Agent</th>
                  <th class="px-4 py-2.5">状态</th>
                  <th class="px-4 py-2.5">层级</th>
                  <th class="px-4 py-2.5 text-right">优先级</th>
                  <th class="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-slate-100">
                <tr v-for="task in recentTasks.slice(0, 8)" :key="task.task_id">
                  <td class="px-4 py-2.5 font-mono text-xs text-slate-700">{{ task.agent_id }}</td>
                  <td class="px-4 py-2.5">
                    <span class="inline-flex rounded-full px-2 py-0.5 text-[10px] font-medium" :class="statusBadge(task.status)">{{ statusLabel(task.status) }}</span>
                  </td>
                  <td class="px-4 py-2.5 text-xs text-slate-500">{{ task.tier }}</td>
                  <td class="px-4 py-2.5 text-right font-mono text-xs text-slate-400">{{ task.priority }}</td>
                  <td class="px-4 py-2.5 text-right">
                    <RouterLink :to="{ name: 'tasks' }" class="text-xs text-indigo-600 hover:underline">详情</RouterLink>
                  </td>
                </tr>
                <tr v-if="!recentTasks.length">
                  <td colspan="5" class="px-4 py-8 text-center text-sm text-slate-400">暂无任务</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- 告警流（增强版） -->
        <div>
          <div class="mb-3 flex items-center justify-between">
            <h3 class="flex items-center gap-2 text-sm font-semibold text-slate-800">
              健康告警
              <span v-if="alertCounts.error + alertCounts.warning + alertCounts.info > 0" class="inline-flex items-center gap-0.5">
                <span v-if="alertCounts.error" class="rounded bg-rose-100 px-1.5 py-0.5 text-[10px] font-semibold text-rose-700">{{ alertCounts.error }}</span>
                <span v-if="alertCounts.warning" class="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700">{{ alertCounts.warning }}</span>
                <span v-if="alertCounts.info" class="rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-semibold text-indigo-700">{{ alertCounts.info }}</span>
              </span>
            </h3>
            <RouterLink to="/gateway" class="text-xs text-indigo-600 hover:underline">网关详情 →</RouterLink>
          </div>

          <div v-if="!alerts.length" class="rounded-xl border border-dashed border-slate-300 bg-white px-4 py-12 text-center">
            <span class="text-3xl">✅</span>
            <p class="mt-2 text-sm font-medium text-slate-700">系统运行正常</p>
            <p class="text-xs text-slate-500">无熔断 · 无积压 · 无交互阻塞</p>
          </div>

          <div v-else class="space-y-2 max-h-96 overflow-auto">
            <div
              v-for="(alert, idx) in alerts"
              :key="idx"
              class="rounded-lg border px-3 py-2.5"
              :class="{
                'border-rose-200 bg-rose-50 text-rose-700': alert.level === 'error',
                'border-amber-200 bg-amber-50 text-amber-800': alert.level === 'warning',
                'border-indigo-200 bg-indigo-50 text-indigo-700': alert.level === 'info',
              }"
            >
              <div class="flex items-start gap-2">
                <span v-if="alert.level === 'error'" class="mt-0.5">🔴</span>
                <span v-else-if="alert.level === 'warning'" class="mt-0.5">🟡</span>
                <span v-else class="mt-0.5">🔵</span>
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-2">
                    <p class="text-xs font-medium">{{ alert.message }}</p>
                    <span v-if="alert.code" class="font-mono text-[10px] opacity-60">{{ alert.code }}</span>
                  </div>
                  <p v-if="alert.detail" class="mt-0.5 text-[11px] opacity-75">{{ alert.detail }}</p>
                </div>
              </div>
            </div>
          </div>

          <!-- 告警规则说明 -->
          <div class="mt-4 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5">
            <p class="text-[10px] font-medium uppercase tracking-wide text-slate-500">8 条阈值规则</p>
            <ul class="mt-1 space-y-0.5 text-[10px] text-slate-500">
              <li>· Lane 熔断器 open / half_open</li>
              <li>· Lane 排队积压 ≥ 50</li>
              <li>· 交互请求被阻塞</li>
              <li>· Lane 手动暂停</li>
              <li>· 失败率 > 10%（窗口 ≥ 20 次）</li>
              <li>· 平均排队 > 30s</li>
              <li>· 系统空闲</li>
            </ul>
          </div>
        </div>
      </div>

      <!-- 任务队列快照 -->
      <div class="mt-6">
        <div class="mb-3 flex items-center justify-between">
          <h3 class="text-sm font-semibold text-slate-800">任务队列</h3>
          <RouterLink to="/tasks" class="text-xs font-medium text-indigo-600 hover:text-indigo-800">
            去任务中心插队 →
          </RouterLink>
        </div>
        <div
          v-if="!queueItems.length"
          class="rounded-xl border border-dashed border-slate-300 bg-white px-4 py-8 text-center text-xs text-slate-400"
        >
          队列为空（5s 自动刷新）
        </div>
        <div v-else class="overflow-hidden rounded-xl border border-slate-200 bg-white">
          <table class="w-full text-sm">
            <thead class="bg-slate-50 text-left text-[11px] font-medium uppercase tracking-wide text-slate-500">
              <tr>
                <th class="px-4 py-2">位次</th>
                <th class="px-4 py-2">任务</th>
                <th class="px-4 py-2">层级</th>
                <th class="px-4 py-2">已等待</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              <tr v-for="item in queueItems" :key="item.task_id">
                <td class="px-4 py-2 font-mono text-xs text-slate-500">#{{ item.position }}</td>
                <td class="px-4 py-2">
                  <RouterLink :to="`/tasks/${item.task_id}`" class="font-mono text-[11px] text-indigo-600 hover:text-indigo-800">
                    {{ item.task_id.slice(0, 10) }}
                  </RouterLink>
                </td>
                <td class="px-4 py-2 text-xs text-slate-600">{{ item.tier }}</td>
                <td class="px-4 py-2 text-xs text-slate-500">
                  {{ typeof item.waiting_s === 'number' ? `${Math.max(0, Math.round(item.waiting_s))}s` : '—' }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Agent 资源分布 -->
      <div class="mt-6">
        <h3 class="mb-3 text-sm font-semibold text-slate-800">Agent 资源分布</h3>
        <div class="grid gap-3 sm:grid-cols-3">
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <div class="flex items-center justify-between">
              <p class="text-xs font-medium uppercase tracking-wide text-slate-500">model 槽</p>
              <span class="text-[10px] text-slate-500">并发=1</span>
            </div>
            <div class="mt-3 space-y-1.5">
              <div v-for="a in agents.filter((x) => x.resource_class === 'model')" :key="a.name" class="flex items-center justify-between text-xs">
                <span class="text-slate-700">{{ a.name }}</span>
                <span v-if="a.supports_batch" class="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] text-indigo-600">batch</span>
              </div>
              <div v-if="!agents.filter((x) => x.resource_class === 'model').length" class="text-xs text-slate-400">暂无</div>
            </div>
          </div>
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <div class="flex items-center justify-between">
              <p class="text-xs font-medium uppercase tracking-wide text-slate-500">io 槽</p>
              <span class="text-[10px] text-slate-500">并发=2</span>
            </div>
            <div class="mt-3 space-y-1.5">
              <div v-for="a in agents.filter((x) => x.resource_class === 'io')" :key="a.name" class="flex items-center justify-between text-xs">
                <span class="text-slate-700">{{ a.name }}</span>
                <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">{{ Math.round(a.estimated_duration_ms / 1000) }}s</span>
              </div>
              <div v-if="!agents.filter((x) => x.resource_class === 'io').length" class="text-xs text-slate-400">暂无</div>
            </div>
          </div>
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <div class="flex items-center justify-between">
              <p class="text-xs font-medium uppercase tracking-wide text-slate-500">cpu 槽</p>
              <span class="text-[10px] text-slate-500">并发=1</span>
            </div>
            <div class="mt-3 space-y-1.5">
              <div v-for="a in agents.filter((x) => x.resource_class === 'cpu')" :key="a.name" class="text-xs text-slate-700">{{ a.name }}</div>
              <div v-if="!agents.filter((x) => x.resource_class === 'cpu').length" class="text-xs text-slate-400">暂无</div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
