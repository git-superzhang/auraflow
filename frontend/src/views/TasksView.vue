<script setup lang="ts">
/**
 * 任务中心页面（重设计：顶栏统计 + 左列表 + 中详情 + 右队列）。
 *
 * 顶部：实时状态统计卡（running / queued / succeeded / failed / cancelled）。
 * 左侧：任务列表 + 筛选 + 分页。
 * 中间：任务详情面板（基本信息 + 步骤时间线 + SSE 实时事件 + 产物）。
 * 右侧：内存队列快照（可折叠），支持插队 / 调整优先级。
 */
import { computed, ref, watch } from 'vue'
import { NButton, NInputNumber, NSelect, useMessage } from 'naive-ui'
import { useRoute, useRouter } from 'vue-router'

import { describeError } from '@/api/client'
import {
  jumpTask,
  updateTaskPriority,
  useTaskQueueQuery,
  useTasksQuery,
  type TaskFilters,
} from '@/api/queries/tasks'
import { useAgentsQuery } from '@/api/queries/agents'
import { useSchedulesQuery } from '@/api/queries/schedules'
import type { TaskQueueItem } from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'
import TaskCreateModal from '@/components/task/TaskCreateModal.vue'
import TaskDetail from '@/components/task/TaskDetail.vue'
import {
  shortId,
  statusLabel,
  statusTone,
  tierLabel,
  toneClass,
  toneDot,
  type Tone,
} from '@/utils/format'

const route = useRoute()
const router = useRouter()
const messageApi = useMessage()

const createVisible = ref(false)

function handleCreated(taskId: string): void {
  selectedId.value = taskId
  void router.push({ name: 'task-detail', params: { taskId } })
  void tasksQuery.refetch()
}

/* ---------------- 筛选 ---------------- */

const status = ref<string>('')
const tier = ref<string>('')
const agentId = ref<string>('')
const scheduleId = ref<string>('')
const limit = ref(20)
const offset = ref(0)
const selectedId = ref<string | null>(null)

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '已定时', value: 'scheduled' },
  { label: '排队中', value: 'queued' },
  { label: '运行中', value: 'running' },
  { label: '已完成', value: 'completed' },
  { label: '失败', value: 'failed' },
  { label: '已取消', value: 'cancelled' },
]

const tierOptions = [
  { label: '全部层级', value: '' },
  { label: '交互', value: 'interactive' },
  { label: '后台', value: 'background' },
  { label: '一次性定时', value: 'scheduled' },
]

const agentsQuery = useAgentsQuery()
const agentOptions = computed(() => [
  { label: '全部 Agent', value: '' },
  ...agentsQuery.data.value?.items.map((a) => ({ label: a.name, value: a.name })) ?? [],
])

const schedulesQuery = useSchedulesQuery()
const scheduleOptions = computed(() => [
  { label: '全部来源', value: '' },
  { label: '手动/一次性', value: '__manual__' },
  ...(schedulesQuery.data.value?.items ?? []).map((s) => ({
    label: `周期 · ${s.agent_id}（${s.cron}）`,
    value: s.id,
  })),
])

const filters = computed<TaskFilters>(() => ({
  status: status.value || undefined,
  tier: tier.value || undefined,
  agent_id: agentId.value || undefined,
  schedule_id:
    scheduleId.value && scheduleId.value !== '__manual__' ? scheduleId.value : undefined,
  limit: limit.value,
  offset: offset.value,
}))

/* ---------------- 任务列表 ---------------- */

const tasksQuery = useTasksQuery(filters)
const items = computed(() => tasksQuery.data.value?.items ?? [])
const total = computed(() => tasksQuery.data.value?.total ?? 0)
const listError = computed(() =>
  tasksQuery.error.value ? describeError(tasksQuery.error.value) : '',
)

// 深链进入 /tasks/:taskId
watch(
  () => route.params.taskId,
  (value) => {
    if (typeof value === 'string' && value) selectedId.value = value
  },
  { immediate: true },
)

// 默认选中第一个
watch(
  items,
  (next) => {
    if (!selectedId.value && next.length) selectedId.value = next[0].task_id
  },
  { immediate: true },
)

function selectTask(id: string): void {
  selectedId.value = id
}

function prevPage(): void {
  offset.value = Math.max(0, offset.value - limit.value)
}

function nextPage(): void {
  if (offset.value + limit.value < total.value) {
    offset.value += limit.value
  }
}

// 换筛选条件时回到第一页
watch([status, tier, agentId, scheduleId], () => {
  offset.value = 0
})

/* ---------------- 顶部统计（基于列表 + 队列聚合） ---------------- */

const queueQuery = useTaskQueueQuery(true)
const queueItems = computed<TaskQueueItem[]>(() => queueQuery.data.value?.items ?? [])

// 从当前列表聚合（近似实时统计）
const stats = computed(() => {
  const counts: Record<string, number> = {
    queued: 0,
    running: 0,
    succeeded: 0,
    completed: 0,
    failed: 0,
    cancelled: 0,
  }
  for (const t of items.value) {
    counts[t.status] = (counts[t.status] ?? 0) + 1
  }
  return counts
})

const statCards = computed(() => [
  {
    key: 'running',
    label: '运行中',
    count: stats.value.running,
    tone: 'sky' as Tone,
    dotClass: 'bg-sky-500 animate-pulse-soft',
    filterStatus: 'running',
  },
  {
    key: 'queued',
    label: '排队中',
    count: queueItems.value.length || stats.value.queued,
    tone: 'indigo' as Tone,
    dotClass: 'bg-indigo-500',
    filterStatus: 'queued',
  },
  {
    key: 'succeeded',
    label: '成功',
    count: stats.value.succeeded + stats.value.completed,
    tone: 'emerald' as Tone,
    dotClass: 'bg-emerald-500',
    filterStatus: 'completed',
  },
  {
    key: 'failed',
    label: '失败',
    count: stats.value.failed,
    tone: 'rose' as Tone,
    dotClass: 'bg-rose-500',
    filterStatus: 'failed',
  },
  {
    key: 'cancelled',
    label: '已取消',
    count: stats.value.cancelled,
    tone: 'amber' as Tone,
    dotClass: 'bg-amber-500',
    filterStatus: 'cancelled',
  },
])

function setStatusFilter(value: string): void {
  status.value = value === status.value ? '' : value
}

/* ---------------- 队列操作 ---------------- */

const queueVisible = ref(true)
const queueBusy = ref<string | null>(null)
const priorityDraft = ref<Record<string, number | null>>({})

const queueError = computed(() => (queueQuery.error.value ? describeError(queueQuery.error.value) : ''))

function tierTone(tier: string): Tone {
  switch (tier) {
    case 'interactive':
      return 'indigo'
    case 'background':
      return 'sky'
    case 'scheduled':
      return 'violet'
    default:
      return 'slate'
  }
}

function draftPriority(item: TaskQueueItem): number {
  const draft = priorityDraft.value[item.task_id]
  return typeof draft === 'number' ? draft : item.priority
}

function setDraftPriority(taskId: string, value: unknown): void {
  priorityDraft.value = { ...priorityDraft.value, [taskId]: typeof value === 'number' ? value : null }
}

function isPriorityDirty(item: TaskQueueItem): boolean {
  return draftPriority(item) !== item.priority
}

function waitingLabel(item: TaskQueueItem): string {
  if (typeof item.waiting_s !== 'number') return '—'
  return `${Math.max(0, Math.round(item.waiting_s))}s`
}

async function refreshBoth(): Promise<void> {
  await Promise.all([queueQuery.refetch(), tasksQuery.refetch()])
}

async function handleDeleted(): Promise<void> {
  selectedId.value = null
  await Promise.all([tasksQuery.refetch(), queueQuery.refetch()])
}

async function handleJump(item: TaskQueueItem): Promise<void> {
  queueBusy.value = item.task_id
  try {
    const result = await jumpTask(item.task_id)
    messageApi.success(
      result.moved
        ? `已插队到队首（优先级 ${result.priority}）`
        : `不在排队中，仅调整优先级为 ${result.priority}`,
    )
    await refreshBoth()
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    queueBusy.value = null
  }
}

async function handlePriority(item: TaskQueueItem): Promise<void> {
  const next = draftPriority(item)
  if (next === item.priority) return
  queueBusy.value = item.task_id
  try {
    const result = await updateTaskPriority(item.task_id, next)
    messageApi.success(
      result.requeued
        ? `优先级已更新为 ${result.priority} 并重排队列`
        : `优先级已更新为 ${result.priority}`,
    )
    priorityDraft.value = { ...priorityDraft.value, [item.task_id]: null }
    await refreshBoth()
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    queueBusy.value = null
  }
}

/* ---------------- 列表辅助 ---------------- */

function rangeLabel(): string {
  if (!total.value) return '0 条'
  const start = offset.value + 1
  const end = Math.min(offset.value + items.value.length, total.value)
  return `${start}-${end} / ${total.value}`
}
</script>

<template>
  <div class="flex h-full flex-col overflow-hidden">
    <!-- 顶部统计条 -->
    <section class="shrink-0 border-b border-slate-200 bg-white">
      <div class="flex flex-wrap items-center gap-3 px-6 py-3">
        <div class="flex items-center gap-2">
          <h2 class="text-sm font-semibold text-slate-900">任务中心</h2>
          <span class="inline-flex items-center gap-1 text-[11px] text-slate-400">
            <span class="h-1.5 w-1.5 animate-pulse-soft rounded-full bg-emerald-500" />
            3s 自动刷新
          </span>
          <span class="ml-1 text-[10px] text-slate-400">
            · 一次性定时与周期计划产出的任务统一在此观测
          </span>
        </div>

        <!-- 统计卡（当前页聚合） -->
        <div class="ml-2 flex flex-wrap items-center gap-1.5">
          <button
            v-for="card in statCards"
            :key="card.key"
            type="button"
            class="flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition"
            :class="[
              status === card.filterStatus
                ? 'border-slate-400 bg-slate-100 text-slate-800'
                : 'border-slate-200 bg-white text-slate-500 hover:border-slate-300 hover:text-slate-700',
            ]"
            @click="setStatusFilter(card.filterStatus)"
          >
            <span class="h-1.5 w-1.5 rounded-full" :class="card.dotClass" />
            {{ card.label }}
            <span class="font-mono text-[11px]">{{ card.count }}</span>
          </button>
          <span class="text-[10px] text-slate-400">当前页</span>
        </div>

        <div class="ml-auto flex items-center gap-1">
          <NButton size="tiny" type="primary" @click="createVisible = true">
            <template #icon><AppIcon name="plus" :size="13" /></template>
            新建任务
          </NButton>
          <NButton
            size="tiny"
            quaternary
            :loading="tasksQuery.isFetching.value || queueQuery.isFetching.value"
            @click="refreshBoth()"
          >
            <template #icon><AppIcon name="refresh" :size="13" /></template>
            刷新
          </NButton>
        </div>
      </div>

      <!-- 筛选行 -->
      <div class="flex flex-wrap items-center gap-2 border-t border-slate-100 px-6 py-2">
        <NSelect v-model:value="agentId" size="small" :options="agentOptions" class="w-44" />
        <NSelect v-model:value="status" size="small" :options="statusOptions" class="w-28" />
        <NSelect v-model:value="tier" size="small" :options="tierOptions" class="w-28" />
        <NSelect v-model:value="scheduleId" size="small" :options="scheduleOptions" class="w-60" />
        <NInputNumber
          v-model:value="limit"
          size="small"
          :min="10"
          :max="100"
          :step="10"
          :show-button="false"
          class="w-20"
        />
        <span class="text-[11px] text-slate-400">条/页</span>

        <span class="ml-auto text-[11px] text-slate-400">{{ rangeLabel() }}</span>
      </div>
    </section>

    <!-- 主体三栏 -->
    <div class="min-h-0 flex-1 overflow-hidden lg:flex">
      <!-- 左侧：任务列表 -->
      <aside class="flex w-80 shrink-0 flex-col border-r border-slate-200 bg-white">
        <div class="min-h-0 flex-1 overflow-y-auto">
          <div
            v-if="listError"
            class="m-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
          >
            {{ listError }}
          </div>

          <div v-else-if="tasksQuery.isPending.value && !items.length" class="space-y-2 p-3">
            <div v-for="i in 5" :key="i" class="h-16 animate-pulse rounded-lg border border-slate-200 bg-slate-50" />
          </div>

          <div v-else-if="!items.length" class="p-8 text-center">
            <AppIcon name="tasks" :size="28" class="mx-auto text-slate-300" />
            <p class="mt-2 text-sm font-medium text-slate-600">暂无任务</p>
            <p class="mt-1 text-xs text-slate-400">调整筛选条件后再查看</p>
          </div>

          <button
            v-for="task in items"
            :key="task.task_id"
            type="button"
            class="flex w-full items-start gap-3 border-l-2 px-4 py-3 text-left transition"
            :class="
              selectedId === task.task_id
                ? 'border-indigo-500 bg-indigo-50/60'
                : 'border-transparent hover:bg-slate-50'
            "
            @click="selectTask(task.task_id)"
          >
            <div
              class="mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-xs"
              :class="toneClass(statusTone(task.status))"
            >
              <AppIcon
                v-if="task.status === 'running' || task.status === 'queued'"
                name="tasks"
                :size="14"
              />
              <AppIcon v-else-if="task.status === 'failed'" name="alert" :size="14" />
              <AppIcon v-else-if="task.status === 'cancelled'" name="close" :size="14" />
              <AppIcon v-else name="check" :size="14" />
            </div>
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5">
                <span class="truncate text-[13px] font-medium text-slate-800">{{ task.agent_id }}</span>
                <span
                  class="h-1.5 w-1.5 rounded-full"
                  :class="[toneDot(statusTone(task.status)), task.status === 'running' ? 'animate-pulse-soft' : '']"
                />
              </div>
              <p class="mt-0.5 font-mono text-[10px] text-slate-400">{{ shortId(task.task_id, 14) }}</p>
              <div class="mt-1 flex items-center gap-x-2 gap-y-0.5 text-[10px] text-slate-400">
                <span>{{ statusLabel(task.status) }}</span>
                <span class="h-1 w-1 rounded-full bg-slate-300" />
                <span>{{ tierLabel(task.tier) }}</span>
                <span class="h-1 w-1 rounded-full bg-slate-300" />
                <span>P{{ task.priority }}</span>
              </div>
            </div>
          </button>
        </div>

        <!-- 分页 -->
        <div v-if="total > limit" class="shrink-0 border-t border-slate-100 px-4 py-2">
          <div class="flex items-center justify-between">
            <NButton size="tiny" secondary :disabled="offset === 0" @click="prevPage">上一页</NButton>
            <span class="text-[11px] text-slate-400">{{ Math.floor(offset / limit) + 1 }} / {{ Math.ceil(total / limit) }} 页</span>
            <NButton
              size="tiny"
              secondary
              :disabled="offset + limit >= total"
              @click="nextPage"
            >下一页</NButton>
          </div>
        </div>
      </aside>

      <!-- 中间：任务详情 -->
      <main class="min-w-0 flex-1 overflow-y-auto bg-slate-50/50">
        <TaskDetail :task-id="selectedId" @deleted="handleDeleted" />
      </main>

      <!-- 右侧：队列面板（可折叠） -->
      <aside
        class="flex shrink-0 flex-col border-l border-slate-200 bg-white transition-all"
        :class="queueVisible ? 'w-80' : 'w-12'"
      >
        <div class="flex items-center justify-between border-b border-slate-100 px-4 py-3" :class="queueVisible ? '' : 'px-0 py-3'">
          <template v-if="queueVisible">
            <h3 class="inline-flex items-center gap-1.5 text-[13px] font-semibold text-slate-900">
              <AppIcon name="tasks" :size="15" class="text-slate-400" />
              队列
            </h3>
            <span class="chip border" :class="toneClass('indigo')">{{ queueItems.length }}</span>
          </template>
          <button
            type="button"
            class="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
            :title="queueVisible ? '收起队列' : '展开队列'"
            @click="queueVisible = !queueVisible"
          >
            <AppIcon :name="queueVisible ? 'chevron-right' : 'chevron-left'" :size="14" />
          </button>
        </div>

        <template v-if="queueVisible">
          <div class="shrink-0 border-b border-slate-100 px-4 py-2 text-[10px] text-slate-400">
            内存队列快照 · 5s 自动刷新
          </div>

          <div class="min-h-0 flex-1 overflow-y-auto">
            <div v-if="queueError" class="m-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
              {{ queueError }}
            </div>

            <div v-else-if="!queueItems.length && !queueQuery.isFetching.value" class="p-6 text-center">
              <AppIcon name="tasks" :size="24" class="mx-auto text-slate-300" />
              <p class="mt-2 text-xs text-slate-400">队列为空</p>
            </div>

            <div v-else class="divide-y divide-slate-100">
              <div
                v-for="item in queueItems"
                :key="item.task_id"
                class="px-4 py-2.5 transition hover:bg-slate-50"
              >
                <div class="flex items-center justify-between">
                  <div class="flex items-center gap-1.5 text-[11px] text-slate-400">
                    <span class="font-mono text-indigo-500">#{{ item.position }}</span>
                    <button
                      type="button"
                      class="font-mono text-indigo-600 hover:text-indigo-800"
                      :title="item.task_id"
                      @click="selectTask(item.task_id)"
                    >
                      {{ shortId(item.task_id, 12) }}
                    </button>
                  </div>
                  <span class="chip border text-[10px]" :class="toneClass(tierTone(item.tier))">
                    {{ tierLabel(item.tier) }}
                  </span>
                </div>
                <div class="mt-1.5 flex items-center gap-2">
                  <div class="flex items-center gap-1">
                    <span class="text-[10px] text-slate-400">优先级</span>
                    <NInputNumber
                      :value="draftPriority(item)"
                      size="tiny"
                      :min="0"
                      :max="100"
                      :show-button="false"
                      class="w-12"
                      @update:value="(value: unknown) => setDraftPriority(item.task_id, value)"
                    />
                  </div>
                  <span class="text-[10px] text-slate-400">等待 {{ waitingLabel(item) }}</span>
                  <div class="ml-auto flex items-center gap-1">
                    <NButton
                      size="tiny"
                      quaternary
                      :disabled="!isPriorityDirty(item)"
                      :loading="queueBusy === item.task_id"
                      @click="handlePriority(item)"
                    >保存</NButton>
                    <NButton
                      size="tiny"
                      secondary
                      type="primary"
                      :loading="queueBusy === item.task_id"
                      @click="handleJump(item)"
                    >插队</NButton>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </template>
      </aside>
    </div>

    <TaskCreateModal v-model:show="createVisible" @created="handleCreated" />
  </div>
</template>
