<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { NButton, NDrawer, NDrawerContent, NPopconfirm } from 'naive-ui'

import { describeError } from '@/api/client'
import {
  useCancelCallMutation,
  useLanesQuery,
  useModelCallStatsQuery,
  useModelCallsQuery,
  usePauseLaneMutation,
  usePreemptCallMutation,
  useResumeLaneMutation,
  type LaneState,
  type ModelCallLogItem,
} from '@/api/queries/gateway'
import AppIcon from '@/components/AppIcon.vue'

/** 本地时区当天 00:00 对应的 UTC ISO 时间，用于「今日调用」统计。 */
function todayStartIso(): string {
  const start = new Date()
  start.setHours(0, 0, 0, 0)
  return start.toISOString()
}

const lanesQuery = useLanesQuery()
const statsQuery = useModelCallStatsQuery(todayStartIso())
const callsQuery = useModelCallsQuery({ limit: 50 })
const pauseMut = usePauseLaneMutation()
const resumeMut = useResumeLaneMutation()
const cancelMut = useCancelCallMutation()
const preemptMut = usePreemptCallMutation()

const laneDetail = ref<LaneState | null>(null)
const callDetail = ref<ModelCallLogItem | null>(null)

const lanes = computed(() => lanesQuery.data.value ?? [])
const stats = computed(() =>
  statsQuery.data.value ?? {
    total: 0,
    success: 0,
    error: 0,
    total_prompt_tokens: 0,
    total_completion_tokens: 0,
  },
)
const calls = computed(() => callsQuery.data.value?.items ?? [])

const listError = computed(() =>
  lanesQuery.error.value ? describeError(lanesQuery.error.value) : '',
)

function statusBadge(call: ModelCallLogItem): string {
  if (call.status === 'ok') return 'bg-emerald-50 text-emerald-700'
  if (call.status.startsWith('queue')) return 'bg-amber-50 text-amber-700'
  return 'bg-rose-50 text-rose-700'
}

function sourceLabel(source: string): string {
  const map: Record<string, string> = {
    chat: '💬 聊天',
    agent: '🤖 Agent',
    api: '🔌 公开',
    system: '⚙️ 系统',
    public: '🌐 API',
  }
  return map[source] ?? source
}

/** 后端时间戳是 UTC（形如 2026-12-03T11:41:54Z），展示时转为本地时间。 */
function timeLabel(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(5, 19).replace('T', ' ')
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

function durationLabel(ms: number | null): string {
  if (ms == null) return '—'
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

function queueWaitLabel(ms: number): string {
  if (!ms) return '直接'
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

async function handlePause(key: string): Promise<void> {
  await pauseMut.mutateAsync({ key, reason: 'maintenance' })
  await lanesQuery.refetch()
}

async function handleResume(key: string): Promise<void> {
  await resumeMut.mutateAsync(key)
  await lanesQuery.refetch()
}

async function handleCancel(key: string, reqId: string): Promise<void> {
  await cancelMut.mutateAsync({ key, reqId })
  await lanesQuery.refetch()
  await callsQuery.refetch()
}

async function handlePreempt(key: string, reqId: string): Promise<void> {
  await preemptMut.mutateAsync({ key, reqId })
  await lanesQuery.refetch()
}

function sourceBadge(source: string | null): string {
  if (!source) return 'bg-slate-100 text-slate-600'
  const map: Record<string, string> = {
    chat: 'bg-indigo-50 text-indigo-700',
    agent: 'bg-violet-50 text-violet-700',
    api: 'bg-emerald-50 text-emerald-700',
    system: 'bg-slate-50 text-slate-700',
    public: 'bg-cyan-50 text-cyan-700',
  }
  return map[source] ?? 'bg-slate-100 text-slate-600'
}

function sourceLabelShort(source: string | null): string {
  if (!source) return '—'
  const map: Record<string, string> = {
    chat: '💬',
    agent: '🤖',
    api: '🔌',
    system: '⚙️',
    public: '🌐',
  }
  return map[source] ?? source
}

function priorityLabel(p: number): string {
  const labels = ['REALTIME', 'API', 'SYSTEM', 'BATCH', 'IDLE']
  return labels[p] ?? `P${p}`
}

function breakerStateColor(state: string): string {
  if (state === 'closed') return 'bg-emerald-500'
  if (state === 'open') return 'bg-rose-500'
  return 'bg-amber-500'
}

function breakerStateLabel(state: string): string {
  if (state === 'closed') return '正常'
  if (state === 'open') return '熔断'
  return '半开'
}

onMounted(() => {
  void lanesQuery.refetch()
  void statsQuery.refetch()
  void callsQuery.refetch()
})

watch(callDetail, (v) => {
  if (v) laneDetail.value = null
})
watch(laneDetail, (v) => {
  if (v) callDetail.value = null
})
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="mx-auto w-full max-w-7xl px-4 py-6 md:px-8">
      <!-- 顶部 KPI -->
      <div class="mb-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="text-xs font-medium uppercase tracking-wide text-slate-500">Provider Lane</p>
          <p class="mt-1 text-2xl font-semibold text-slate-900">{{ lanes.length }}</p>
          <p class="mt-0.5 text-xs text-slate-500">当前已知通道</p>
        </div>
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="text-xs font-medium uppercase tracking-wide text-slate-500">今日调用</p>
          <p class="mt-1 text-2xl font-semibold text-slate-900">{{ stats.total.toLocaleString() }}</p>
          <p class="mt-0.5 text-xs text-slate-500">成功 {{ stats.success }} · 失败 {{ stats.error }}</p>
        </div>
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="text-xs font-medium uppercase tracking-wide text-slate-500">成功率</p>
          <p class="mt-1 text-2xl font-semibold" :class="stats.total === 0 ? 'text-slate-400' : stats.error === 0 ? 'text-emerald-600' : 'text-amber-600'">
            {{ stats.total === 0 ? '—' : ((stats.success / stats.total) * 100).toFixed(1) }}%
          </p>
          <p class="mt-0.5 text-xs text-slate-500">基于今日调用</p>
        </div>
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="text-xs font-medium uppercase tracking-wide text-slate-500">Token 消耗</p>
          <p class="mt-1 text-2xl font-semibold text-slate-900">
            {{ ((stats.total_prompt_tokens + stats.total_completion_tokens) / 1000).toFixed(1) }}k
          </p>
          <p class="mt-0.5 text-xs text-slate-500">提示词 {{ (stats.total_prompt_tokens / 1000).toFixed(1) }}k / 输出 {{ (stats.total_completion_tokens / 1000).toFixed(1) }}k</p>
        </div>
      </div>

      <!-- Lane 卡片网格 -->
      <div class="mb-6">
        <div class="mb-3 flex items-center justify-between">
          <h3 class="text-sm font-semibold text-slate-800">Provider Lane 实时状态</h3>
          <div class="flex items-center gap-2 text-xs text-slate-500">
            <span class="flex items-center gap-1">
              <span class="h-1.5 w-1.5 animate-pulse rounded-full bg-indigo-500" />
              每 3s 自动刷新
            </span>
            <NButton size="tiny" secondary :loading="lanesQuery.isFetching.value" @click="lanesQuery.refetch()">
              <template #icon><AppIcon name="refresh" :size="12" /></template>
              刷新
            </NButton>
          </div>
        </div>

        <div v-if="lanesQuery.isPending.value && !lanes.length" class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <div v-for="i in 3" :key="i" class="h-48 animate-pulse rounded-xl border border-slate-200 bg-white" />
        </div>

        <div v-else-if="listError" class="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {{ listError }}
        </div>

        <div v-else-if="!lanes.length" class="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
          <p class="text-sm font-medium text-slate-700">暂无已访问的 Provider</p>
          <p class="mt-1 text-xs text-slate-500">模型被调用后自动创建 Lane</p>
        </div>

        <div v-else class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <div
            v-for="lane in lanes"
            :key="lane.key"
            class="group relative overflow-hidden rounded-xl border bg-white transition hover:shadow-md"
            :class="lane.paused ? 'border-amber-200' : lane.breaker_state === 'open' ? 'border-rose-200' : 'border-slate-200'"
          >
            <!-- 状态条 -->
            <div class="absolute left-0 top-0 h-full w-1"
                 :class="lane.paused ? 'bg-amber-400' : lane.breaker_state === 'open' ? 'bg-rose-400' : lane.breaker_state === 'half_open' ? 'bg-amber-400' : 'bg-emerald-400'" />

            <div class="p-4">
              <!-- 头部 -->
              <div class="flex items-start justify-between gap-2">
                <div class="min-w-0">
                  <h4 class="truncate text-sm font-semibold text-slate-900">{{ lane.key }}</h4>
                  <p class="mt-0.5 text-xs text-slate-500">
                    并发 {{ lane.max_concurrency }} · 熔断
                    <span class="ml-1 inline-flex items-center gap-1">
                      <span class="h-1.5 w-1.5 rounded-full" :class="breakerStateColor(lane.breaker_state)" />
                      {{ breakerStateLabel(lane.breaker_state) }}
                    </span>
                  </p>
                </div>
                <div class="flex items-center gap-1">
                  <NButton
                    v-if="!lane.paused"
                    size="tiny"
                    quaternary
                    type="warning"
                    :loading="pauseMut.isPending.value"
                    @click.stop="handlePause(lane.key)"
                  >暂停</NButton>
                  <NButton
                    v-else
                    size="tiny"
                    quaternary
                    type="success"
                    :loading="resumeMut.isPending.value"
                    @click.stop="handleResume(lane.key)"
                  >恢复</NButton>
                </div>
              </div>

              <!-- 指标 -->
              <div class="mt-4 grid grid-cols-2 gap-3">
                <div>
                  <p class="text-[10px] uppercase tracking-wide text-slate-400">在途</p>
                  <p class="mt-0.5 text-xl font-semibold text-slate-900">{{ lane.in_flight }}</p>
                </div>
                <div>
                  <p class="text-[10px] uppercase tracking-wide text-slate-400">等待</p>
                  <p class="mt-0.5 text-xl font-semibold"
                     :class="lane.waiting > 0 ? 'text-amber-600' : 'text-slate-900'">
                    {{ lane.waiting }}
                    <span v-if="lane.interactive_pending" class="ml-1 text-[10px] font-medium text-indigo-600">
                      有交互请求
                    </span>
                  </p>
                </div>
              </div>

              <!-- ETA -->
              <div v-if="lane.waiting > 0" class="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
                <span class="font-medium">预计等待：</span>{{ Math.round(lane.estimated_wait_s) }}s
              </div>

              <!-- 熔断统计 -->
              <div v-if="lane.breaker_failure_count > 0" class="mt-2 text-[10px] text-slate-500">
                最近窗口：{{ lane.breaker_failure_count }}/{{ lane.breaker_total_count }} 失败
              </div>

              <!-- 暂停原因 -->
              <div v-if="lane.paused && lane.paused_reason" class="mt-2 text-[10px] text-amber-700">
                原因：{{ lane.paused_reason }}
              </div>
            </div>

            <button class="absolute inset-0 cursor-pointer opacity-0" @click="laneDetail = lane" />
          </div>
        </div>
      </div>

      <!-- 调用日志流 -->
      <div>
        <div class="mb-3 flex items-center justify-between">
          <h3 class="text-sm font-semibold text-slate-800">最近模型调用</h3>
          <div class="flex items-center gap-2 text-xs text-slate-500">
            <span class="flex items-center gap-1">
              <span class="h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-500" />
              自动刷新
            </span>
            <NButton size="tiny" secondary :loading="callsQuery.isFetching.value" @click="callsQuery.refetch()">
              <template #icon><AppIcon name="refresh" :size="12" /></template>
              刷新
            </NButton>
          </div>
        </div>

        <div class="overflow-hidden rounded-xl border border-slate-200 bg-white">
          <table class="w-full text-sm">
            <thead class="bg-slate-50 text-left text-[11px] font-medium uppercase tracking-wide text-slate-500">
              <tr>
                <th class="px-4 py-2.5">时间</th>
                <th class="px-4 py-2.5">来源</th>
                <th class="px-4 py-2.5">Provider</th>
                <th class="px-4 py-2.5">模型</th>
                <th class="px-4 py-2.5">状态</th>
                <th class="px-4 py-2.5 text-right">排队</th>
                <th class="px-4 py-2.5 text-right">耗时</th>
                <th class="px-4 py-2.5 text-right">输出 TPS</th>
                <th class="px-4 py-2.5" />
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              <tr v-if="!calls.length">
                <td colspan="9" class="px-4 py-8 text-center text-sm text-slate-400">
                  暂无调用记录
                </td>
              </tr>
              <tr
                v-for="call in calls"
                :key="call.call_id"
                class="group cursor-pointer transition hover:bg-slate-50"
                @click="callDetail = call"
              >
                <td class="px-4 py-2.5 font-mono text-xs text-slate-500">{{ timeLabel(call.ts_queued) }}</td>
                <td class="px-4 py-2.5 text-xs">{{ sourceLabel(call.source) }}</td>
                <td class="px-4 py-2.5 font-mono text-xs text-slate-700">{{ call.provider_key }}</td>
                <td class="px-4 py-2.5">
                  <span v-if="call.target" class="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-700">{{ call.target }}</span>
                </td>
                <td class="px-4 py-2.5">
                  <span class="inline-flex rounded-full px-2 py-0.5 text-[10px] font-medium" :class="statusBadge(call)">{{ call.status }}</span>
                </td>
                <td class="px-4 py-2.5 text-right font-mono text-xs text-slate-500">{{ queueWaitLabel(call.queue_wait_ms) }}</td>
                <td class="px-4 py-2.5 text-right font-mono text-xs">{{ durationLabel(call.duration_ms) }}</td>
                <td class="px-4 py-2.5 text-right font-mono text-xs">
                  <span v-if="call.tokens_per_sec != null && call.tokens_per_sec > 0" :class="call.tokens_per_sec >= 7 ? 'text-emerald-600' : 'text-amber-600'">
                    {{ call.tokens_per_sec.toFixed(1) }}
                  </span>
                  <span v-else class="text-slate-300">—</span>
                </td>
                <td class="px-4 py-2.5">
                  <button class="text-slate-400 opacity-0 transition group-hover:opacity-100" title="查看详情">
                    <AppIcon name="external" :size="14" />
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- Lane 详情抽屉 -->
    <NDrawer
      :show="laneDetail !== null"
      :width="480"
      placement="right"
      @update:show="(v: boolean) => v || (laneDetail = null)"
    >
      <NDrawerContent :title="laneDetail ? `Lane · ${laneDetail.key}` : 'Lane 详情'" closable>
        <template v-if="laneDetail">
          <div class="space-y-4">
            <!-- 并发/熔断概览 -->
            <div class="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div class="flex items-center justify-between">
                <div>
                  <p class="text-[10px] uppercase text-slate-500">并发配置</p>
                  <p class="mt-1 text-lg font-semibold text-slate-900">{{ laneDetail.max_concurrency }}</p>
                </div>
                <div class="flex items-center gap-2 text-xs text-slate-500">
                  <span class="flex h-2.5 w-2.5 rounded-full" :class="breakerStateColor(laneDetail.breaker_state)" />
                  <span>{{ breakerStateLabel(laneDetail.breaker_state) }}</span>
                </div>
              </div>
              <div v-if="laneDetail.breaker_failure_count > 0" class="mt-2 text-[10px] text-slate-500">
                最近窗口：{{ laneDetail.breaker_failure_count }}/{{ laneDetail.breaker_total_count }} 失败
              </div>
            </div>

            <!-- 在途调用明细 -->
            <div v-if="(laneDetail.in_flight_items?.length ?? 0) > 0">
              <p class="mb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                在途 ({{ laneDetail.in_flight_items.length }})
              </p>
              <div class="space-y-2">
                <div
                  v-for="item in laneDetail.in_flight_items"
                  :key="item.req_id"
                  class="rounded-lg border border-emerald-200 bg-emerald-50/40 p-2.5"
                >
                  <div class="flex items-center justify-between">
                    <div class="flex items-center gap-2 min-w-0">
                      <span class="inline-flex rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                        {{ item.req_id.slice(0, 8) }}…
                      </span>
                      <span :class="['inline-flex rounded px-1.5 py-0.5 text-[10px]', sourceBadge(item.source)]">
                        {{ sourceLabelShort(item.source) }}
                      </span>
                      <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                        {{ priorityLabel(item.priority) }}
                      </span>
                    </div>
                    <NPopconfirm @positive-click="handleCancel(laneDetail!.key, item.req_id)">
                      <template #trigger>
                        <button
                          class="rounded px-2 py-1 text-[11px] font-medium text-rose-700 transition hover:bg-rose-100 disabled:opacity-50"
                          :disabled="cancelMut.isPending.value"
                        >取消</button>
                      </template>
                      确定取消这次调用？（当前在途的生成会被终止）
                    </NPopconfirm>
                  </div>
                  <p v-if="item.agent_id" class="mt-1 truncate text-[10px] text-slate-500">
                    agent: {{ item.agent_id }}
                    <template v-if="item.task_id"> · task: {{ item.task_id.slice(0, 8) }}…</template>
                  </p>
                </div>
              </div>
            </div>

            <!-- 等待队列明细 -->
            <div v-if="(laneDetail.waiting_items?.length ?? 0) > 0">
              <p class="mb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                排队中 ({{ laneDetail.waiting_items.length }})
                <span v-if="laneDetail.estimated_wait_s > 0" class="ml-1 text-slate-400">
                  · 预计 {{ Math.round(laneDetail.estimated_wait_s) }}s
                </span>
              </p>
              <div class="space-y-2">
                <div
                  v-for="item in laneDetail.waiting_items"
                  :key="item.req_id"
                  class="rounded-lg border border-amber-200 bg-amber-50/40 p-2.5"
                >
                  <div class="flex items-center justify-between">
                    <div class="flex items-center gap-2 min-w-0">
                      <span class="inline-flex rounded bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                        {{ item.req_id.slice(0, 8) }}…
                      </span>
                      <span :class="['inline-flex rounded px-1.5 py-0.5 text-[10px]', sourceBadge(item.source)]">
                        {{ sourceLabelShort(item.source) }}
                      </span>
                      <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                        {{ priorityLabel(item.priority) }}
                      </span>
                    </div>
                    <div class="flex items-center gap-1">
                      <button
                        class="rounded px-2 py-1 text-[11px] font-medium text-indigo-700 transition hover:bg-indigo-100 disabled:opacity-50"
                        :disabled="preemptMut.isPending.value"
                        @click="handlePreempt(laneDetail!.key, item.req_id)"
                      >插队</button>
                      <NPopconfirm @positive-click="handleCancel(laneDetail!.key, item.req_id)">
                        <template #trigger>
                          <button
                            class="rounded px-2 py-1 text-[11px] font-medium text-rose-700 transition hover:bg-rose-100 disabled:opacity-50"
                            :disabled="cancelMut.isPending.value"
                          >取消</button>
                        </template>
                        确定取消这次排队请求？
                      </NPopconfirm>
                    </div>
                  </div>
                  <p v-if="item.agent_id" class="mt-1 truncate text-[10px] text-slate-500">
                    agent: {{ item.agent_id }}
                    <template v-if="item.task_id"> · task: {{ item.task_id.slice(0, 8) }}…</template>
                  </p>
                </div>
              </div>
            </div>

            <div
              v-if="!((laneDetail.in_flight_items?.length ?? 0) > 0) && !((laneDetail.waiting_items?.length ?? 0) > 0)"
              class="rounded-lg border border-dashed border-slate-200 p-4 text-center text-xs text-slate-400"
            >
              当前无在途或排队调用
            </div>

            <!-- 暂停/熔断原因 -->
            <div v-if="laneDetail.paused && laneDetail.paused_reason" class="rounded-lg bg-amber-50 p-3 text-xs text-amber-700">
              ⏸ 已暂停：{{ laneDetail.paused_reason }}
            </div>
            <div v-if="laneDetail.interactive_pending" class="rounded-lg bg-indigo-50 p-3 text-xs text-indigo-700">
              ⚠️ 有交互请求被批处理阻塞
            </div>
          </div>
        </template>
      </NDrawerContent>
    </NDrawer>

    <!-- 调用详情抽屉 -->
    <NDrawer
      :show="callDetail !== null"
      :width="480"
      placement="right"
      @update:show="(v: boolean) => v || (callDetail = null)"
    >
      <NDrawerContent :title="callDetail ? `调用 · ${callDetail.call_id.slice(0, 8)}...` : '调用详情'" closable>
        <template v-if="callDetail">
          <div class="space-y-4">
            <div class="grid grid-cols-2 gap-3">
              <div class="rounded-lg border border-slate-200 p-3">
                <p class="text-[10px] uppercase text-slate-500">状态</p>
                <p class="mt-1 text-lg font-semibold"
                   :class="callDetail.status === 'ok' ? 'text-emerald-600' : 'text-rose-600'">
                  {{ callDetail.status }}
                </p>
              </div>
              <div class="rounded-lg border border-slate-200 p-3">
                <p class="text-[10px] uppercase text-slate-500">来源</p>
                <p class="mt-1 text-sm font-medium text-slate-900">{{ sourceLabel(callDetail.source) }}</p>
              </div>
            </div>

            <div class="rounded-lg border border-slate-200 p-3">
              <p class="text-[10px] uppercase text-slate-500">目标模型</p>
              <p class="mt-1 font-mono text-sm">{{ callDetail.registry_key ?? callDetail.target }}</p>
              <p class="mt-0.5 text-xs text-slate-500">{{ callDetail.provider_key }} / {{ callDetail.model_id ?? '—' }}</p>
            </div>

            <div class="grid grid-cols-3 gap-3">
              <div class="rounded-lg border border-slate-200 p-2">
                <p class="text-[10px] uppercase text-slate-500">排队</p>
                <p class="mt-0.5 text-sm font-semibold">{{ queueWaitLabel(callDetail.queue_wait_ms) }}</p>
              </div>
              <div class="rounded-lg border border-slate-200 p-2">
                <p class="text-[10px] uppercase text-slate-500">耗时</p>
                <p class="mt-0.5 text-sm font-semibold">{{ durationLabel(callDetail.duration_ms) }}</p>
              </div>
              <div class="rounded-lg border border-slate-200 p-2">
                <p class="text-[10px] uppercase text-slate-500">TPS</p>
                <p class="mt-0.5 text-sm font-semibold">{{ callDetail.tokens_per_sec?.toFixed(1) ?? '—' }}</p>
              </div>
            </div>

            <div class="grid grid-cols-2 gap-3">
              <div class="rounded-lg border border-slate-200 p-3">
                <p class="text-[10px] uppercase text-slate-500">提示词 Token</p>
                <p class="mt-1 text-sm font-semibold">{{ callDetail.prompt_tokens }}</p>
              </div>
              <div class="rounded-lg border border-slate-200 p-3">
                <p class="text-[10px] uppercase text-slate-500">输出 Token</p>
                <p class="mt-1 text-sm font-semibold">{{ callDetail.completion_tokens }}</p>
              </div>
            </div>

            <div v-if="callDetail.output_preview" class="rounded-lg border border-slate-200 p-3">
              <p class="text-[10px] uppercase text-slate-500 mb-2">输出预览</p>
              <p class="text-xs text-slate-700 whitespace-pre-wrap line-clamp-6">{{ callDetail.output_preview }}</p>
            </div>

            <div v-if="callDetail.error_type" class="rounded-lg bg-rose-50 p-3 text-xs text-rose-700">
              错误类型：{{ callDetail.error_type }}
            </div>
          </div>
        </template>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>
