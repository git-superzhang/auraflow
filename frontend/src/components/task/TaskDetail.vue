<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { NButton, NModal, NPopconfirm, NSelect, useMessage } from 'naive-ui'

import { apiPath, describeError } from '@/api/client'
import {
  cancelTask,
  deleteTask,
  downloadArtifact,
  getArtifactPreview,
  resumeRun,
  useBatchItemsQuery,
  useRetryBatchMutation,
  useTaskArtifactsQuery,
  useTaskQuery,
} from '@/api/queries/tasks'
import { SseClient, type SseStatus } from '@/api/sse'
import type { ArtifactDetail, ReembedProgress, SsePayload } from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'
import StepTimeline from '@/components/task/StepTimeline.vue'
import type { TimelineStep } from '@/components/task/types'
import { useAuthStore } from '@/stores/auth'
import {
  formatDateTime,
  shortId,
  statusLabel,
  statusTone,
  tierLabel,
  toneClass,
  toneDot,
} from '@/utils/format'

const props = defineProps<{ taskId: string | null }>()
const emit = defineEmits<{ deleted: [taskId: string] }>()
const messageApi = useMessage()
const auth = useAuthStore()
const taskQuery = useTaskQuery(() => props.taskId)
const task = computed(() => taskQuery.data.value ?? null)

const action = ref<'' | 'cancel' | 'resume' | 'delete'>('')
const streamState = ref<SseStatus | 'idle'>('idle')
const liveEvents = ref<{ seq: number; event: string; text: string; at: number }[]>([])
const liveSteps = ref<Record<string, { status: string; order: number; progress?: number }>>({})
const liveArtifacts = ref<{ artifactId: string; kind: string }[]>([])

const artifactQuery = useTaskArtifactsQuery(
  () => props.taskId,
  () => Boolean(task.value),
)
const artifactItems = computed(() => artifactQuery.data.value?.items ?? [])
const previewArtifact = ref<ArtifactDetail | null>(null)
const previewLoading = ref(false)
const downloadingId = ref<string | null>(null)

const batchStatus = ref('')
const batchOffset = ref(0)
const batchQuery = useBatchItemsQuery(
  () => props.taskId,
  batchStatus,
  batchOffset,
  () => Boolean(task.value),
)
const batchSummary = computed(
  () =>
    batchQuery.data.value?.summary ?? {
      pending: 0,
      done: 0,
      failed: 0,
      skipped: 0,
      total: 0,
    },
)
const batchItems = computed(() => batchQuery.data.value?.items ?? [])
const retryBatchMut = useRetryBatchMutation()

let client: SseClient | null = null

const latestRun = computed(() => {
  const runs = task.value?.runs ?? []
  return runs.length ? runs[runs.length - 1] : null
})

const isActive = computed(() => task.value?.status === 'queued' || task.value?.status === 'running')
const isCancellable = computed(
  () =>
    task.value?.status === 'scheduled' ||
    task.value?.status === 'queued' ||
    task.value?.status === 'running',
)

/** P1：展示最新 Run 的 Agent 输出（编排调试 / 结果核查）。 */
const outputJson = computed(() => {
  const output = latestRun.value?.output
  if (!output || !Object.keys(output).length) return ''
  return JSON.stringify(output, null, 2)
})
const canCancel = computed(() => isCancellable.value)
const canDelete = computed(() => Boolean(task.value) && !isCancellable.value)
const canResume = computed(() => Boolean(task.value?.resumable) && !isCancellable.value)
const reembedProgress = computed<ReembedProgress | null>(() => {
  const progress = task.value?.progress
  if (!progress || typeof progress !== 'object' || !('total' in progress)) return null
  return progress as ReembedProgress
})
const reembedPercent = computed(() => {
  const progress = reembedProgress.value
  if (!progress || !progress.total) return progress?.committed ? 100 : 0
  return Math.min(100, Math.round((progress.processed / progress.total) * 100))
})

const queryError = computed(() =>
  taskQuery.error.value ? describeError(taskQuery.error.value) : '',
)

const timelineSteps = computed<TimelineStep[]>(() => {
  const map = new Map<string, TimelineStep>()
  for (const step of latestRun.value?.steps ?? []) {
    map.set(step.name, {
      name: step.name,
      order: step.order,
      status: step.status,
      durationMs: step.duration_ms,
    })
  }
  for (const [name, live] of Object.entries(liveSteps.value)) {
    const existing = map.get(name)
    map.set(name, {
      name,
      order: existing?.order ?? live.order,
      status: live.status,
      durationMs: existing?.durationMs ?? null,
      progress: live.progress,
    })
  }
  return [...map.values()]
})

function resetLive(): void {
  liveEvents.value = []
  liveSteps.value = {}
  liveArtifacts.value = []
}

function stopStream(): void {
  if (client) {
    client.close()
    client = null
  }
  streamState.value = 'idle'
}

function describeEvent(event: string, payload: SsePayload): string {
  switch (event) {
    case 'run_started':
      return `Run 开始 · ${shortId(String(payload.run_id ?? ''))}`
    case 'step_started':
      return `步骤开始 · ${payload.step_name}`
    case 'step_progress':
      return `步骤进度 · ${payload.step_name} ${Math.round((payload.progress ?? 0) * 100)}%`
    case 'tool_called':
      return `调用工具 · ${payload.tool}`
    case 'artifact_created':
      return `生成产物 · ${payload.kind} ${shortId(String(payload.artifact_id ?? ''))}`
    case 'warning':
      return `警告 · ${payload.message ?? payload.code ?? ''}`
    case 'error':
      return `错误 · ${payload.message ?? payload.code ?? ''}`
    case 'run_completed':
      return `Run 结束 · ${statusLabel(String(payload.status ?? ''))}`
    default:
      return event
  }
}

function handleEvent(event: string, payload: SsePayload): void {
  liveEvents.value.unshift({
    seq: payload.seq,
    event,
    text: describeEvent(event, payload),
    at: Date.now(),
  })
  if (liveEvents.value.length > 40) liveEvents.value.length = 40

  if (event === 'step_started' || event === 'step_progress') {
    const name = String(payload.step_name ?? '')
    if (name) {
      const existing = liveSteps.value[name]
      liveSteps.value[name] = {
        status: 'running',
        order: Number(payload.order) || existing?.order || Object.keys(liveSteps.value).length + 1,
        progress: typeof payload.progress === 'number' ? payload.progress : existing?.progress,
      }
    }
  }

  if (event === 'artifact_created' && payload.artifact_id) {
    liveArtifacts.value.push({
      artifactId: String(payload.artifact_id),
      kind: String(payload.kind ?? 'file'),
    })
    void artifactQuery.refetch()
  }

  if (event === 'run_completed' || event === 'error') {
    void taskQuery.refetch()
  }
}

function subscribe(): void {
  if (!props.taskId) return
  stopStream()
  const url = apiPath(`/tasks/${props.taskId}/events`)
  client = new SseClient({
    url,
    getToken: () => auth.accessToken,
    terminalEvents: ['run_completed', 'error'],
    onEvent: (event, payload) => handleEvent(event, payload as unknown as SsePayload),
    onStatus: (status) => {
      streamState.value = status
    },
    onUnauthorized: () => auth.refreshAccess(),
  })
  client.start()
}

function syncStream(): void {
  if (!props.taskId || !task.value) {
    stopStream()
    return
  }
  if (isActive.value) {
    if (!client) subscribe()
  } else {
    stopStream()
  }
}

watch(
  () => props.taskId,
  () => {
    stopStream()
    resetLive()
    if (props.taskId) void taskQuery.refetch()
  },
)

watch(
  () => [props.taskId, task.value?.status] as const,
  () => syncStream(),
  { immediate: true },
)

onBeforeUnmount(() => stopStream())

async function runAction(
  kind: 'cancel' | 'resume',
  actionFn: () => Promise<void>,
  successText: string,
): Promise<void> {
  action.value = kind
  try {
    await actionFn()
    messageApi.success(successText)
    await taskQuery.refetch()
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    action.value = ''
  }
}

function cancelTaskAction(): void {
  if (!props.taskId) return
  void runAction(
    'cancel',
    async () => {
      await cancelTask(props.taskId!)
    },
    '任务已取消',
  )
}

function resumeRunAction(): void {
  const run = latestRun.value
  if (!props.taskId || !run) return
  void runAction(
    'resume',
    async () => {
      await resumeRun(props.taskId!, run.run_id)
    },
    '已创建恢复 Run',
  )
}

async function removeTask(): Promise<void> {
  if (!props.taskId) return
  const taskId = props.taskId
  action.value = 'delete'
  try {
    await deleteTask(taskId)
    stopStream()
    resetLive()
    messageApi.success('任务已删除')
    emit('deleted', taskId)
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    action.value = ''
  }
}

async function preview(item: { artifact_id: string }): Promise<void> {
  previewLoading.value = true
  try {
    previewArtifact.value = await getArtifactPreview(item.artifact_id)
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    previewLoading.value = false
  }
}

async function download(item: Parameters<typeof downloadArtifact>[0]): Promise<void> {
  downloadingId.value = item.artifact_id
  try {
    await downloadArtifact(item)
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    downloadingId.value = null
  }
}

async function retryFailed(): Promise<void> {
  if (!props.taskId) return
  try {
    const result = await retryBatchMut.mutateAsync({ taskId: props.taskId })
    messageApi.success(`已重置 ${(result as { reset?: number }).reset ?? 0} 条失败项并重新入队`)
    await taskQuery.refetch()
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

async function retryItem(itemKey: string): Promise<void> {
  if (!props.taskId) return
  try {
    await retryBatchMut.mutateAsync({ taskId: props.taskId, itemKey })
    messageApi.success('失败项已重置并重新入队')
    await taskQuery.refetch()
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

function artifactSize(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}

const streamLabel = computed(() => {
  switch (streamState.value) {
    case 'connecting':
      return '连接事件流…'
    case 'open':
      return '实时订阅中'
    case 'reconnecting':
      return '断线重连中'
    case 'closed':
      return '事件流已结束'
    case 'failed':
      return '事件流中断'
    default:
      return '未订阅'
  }
})
</script>

<template>
  <div class="h-full">
    <div
      v-if="!taskId"
      class="flex h-full min-h-[320px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-300 bg-white px-6 text-center"
    >
      <AppIcon name="tasks" :size="28" class="text-slate-300" />
      <p class="mt-3 text-sm font-medium text-slate-600">选择左侧任务查看详情</p>
      <p class="mt-1 text-xs text-slate-400">支持查看运行步骤、实时事件、取消与恢复</p>
    </div>

    <div v-else-if="taskQuery.isPending.value && !task" class="space-y-3">
      <div class="h-32 animate-pulse rounded-xl border border-slate-200 bg-white" />
      <div class="h-48 animate-pulse rounded-xl border border-slate-200 bg-white" />
    </div>

    <div
      v-else-if="queryError"
      class="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
    >
      <p>{{ queryError }}</p>
      <button class="mt-2 text-xs font-medium underline" @click="taskQuery.refetch()">重新加载</button>
    </div>

    <div v-else-if="task" class="space-y-4">
      <section class="panel p-4">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="text-sm font-semibold text-slate-900">{{ task.agent_id }}</h2>
              <span class="chip border" :class="toneClass(statusTone(task.status))">
                <span
                  class="h-1.5 w-1.5 rounded-full"
                  :class="[toneDot(statusTone(task.status)), isActive ? 'animate-pulse-soft' : '']"
                />
                {{ statusLabel(task.status) }}
              </span>
              <span class="chip bg-slate-100 text-slate-600">{{ tierLabel(task.tier) }}</span>
            </div>
            <p class="mt-1 font-mono text-[11px] text-slate-400">{{ task.task_id }}</p>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <NButton size="small" quaternary :loading="taskQuery.isFetching.value" @click="taskQuery.refetch()">
              <template #icon>
                <AppIcon name="refresh" :size="14" />
              </template>
              刷新
            </NButton>
            <NPopconfirm v-if="canCancel" @positive-click="cancelTaskAction">
              <template #trigger>
                <NButton size="small" secondary type="error" :loading="action === 'cancel'">
                  取消任务
                </NButton>
              </template>
              确认取消该任务？运行中的 Run 会被终止。
            </NPopconfirm>
            <NButton v-if="canResume" size="small" secondary :loading="action === 'resume'" @click="resumeRunAction">
              {{ task.agent_id === 'reindex_vectors' ? '从头发起重嵌（复用任务）' : '恢复 Run' }}
            </NButton>
            <NPopconfirm v-if="canDelete" @positive-click="removeTask">
              <template #trigger>
                <NButton size="small" secondary type="error" :loading="action === 'delete'">
                  删除任务
                </NButton>
              </template>
              删除后将清理该任务的 Run、步骤、产物、断点与事件，且不可恢复。确认删除？
            </NPopconfirm>
          </div>
        </div>

        <dl class="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-4">
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">类型</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ task.type }}</dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">超时</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ task.timeout_s }}s</dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">创建时间</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ formatDateTime(task.created_at) }}</dd>
          </div>
          <div v-if="task.scheduled_at" class="rounded-lg border border-violet-200 bg-violet-50 px-2.5 py-2">
            <dt class="text-[10px] text-violet-500">计划执行</dt>
            <dd class="mt-0.5 text-xs font-medium text-violet-700">{{ formatDateTime(task.scheduled_at) }}</dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">执行次数</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ task.attempt }}</dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">开始时间</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ formatDateTime(task.started_at) }}</dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">结束时间</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ formatDateTime(task.finished_at) }}</dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">优先级</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ task.priority }}</dd>
          </div>
          <div v-if="task.lease_owner" class="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-2">
            <dt class="text-[10px] text-sky-500">租约 / 心跳</dt>
            <dd class="mt-0.5 truncate font-mono text-[10px] text-sky-700" :title="task.lease_owner">
              {{ shortId(task.lease_owner, 16) }}
            </dd>
            <dd class="text-[10px] text-sky-600">{{ formatDateTime(task.heartbeat_at) }}</dd>
          </div>
          <div v-if="task.cancel_requested" class="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2">
            <dt class="text-[10px] text-amber-500">取消请求</dt>
            <dd class="mt-0.5 text-xs font-medium text-amber-700">等待执行者收尾</dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">Run 数</dt>
            <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ task.runs.length }}</dd>
          </div>
          <div v-if="task.workflow_id" class="rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-2">
            <dt class="text-[10px] text-indigo-500">编排来源</dt>
            <dd class="mt-0.5 truncate font-mono text-xs font-medium text-indigo-700">
              {{ shortId(task.workflow_id, 8) }} · step {{ task.step_seq ?? '—' }}
            </dd>
          </div>
          <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
            <dt class="text-[10px] text-slate-400">幂等键</dt>
            <dd class="mt-0.5 truncate font-mono text-xs text-slate-700">
              {{ task.idempotency_key ? shortId(task.idempotency_key, 12) : '—' }}
            </dd>
          </div>
        </dl>

        <section
          v-if="task.agent_id === 'reindex_vectors' && reembedProgress"
          class="mt-4 rounded-xl border border-sky-200 bg-sky-50/60 px-4 py-3"
        >
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <span class="font-semibold text-slate-700">知识向量重嵌</span>
            <span class="chip bg-white text-slate-600">{{ reembedProgress.status }}</span>
            <span class="font-mono text-[11px] text-slate-500">{{ reembedProgress.target_model }}</span>
            <span class="ml-auto text-[11px] text-slate-600">
              已生成 {{ reembedProgress.processed }} / {{ reembedProgress.total }}
            </span>
          </div>
          <div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
            <div class="h-full rounded-full bg-sky-500" :style="{ width: `${reembedPercent}%` }" />
          </div>
          <p class="mt-2 text-[11px] leading-5 text-slate-500">
            阶段：{{ reembedProgress.phase || reembedProgress.status }}；
            {{ reembedProgress.committed ? '已原子切换，旧向量已一次性替换。' : '尚未提交，旧向量仍保留并可检索。' }}
            重启/失败后可复用同一任务从头全量重试；不支持从已生成向量断点续跑。
          </p>
          <p v-if="reembedProgress.error" class="mt-1 break-words text-[11px] text-rose-700">
            {{ reembedProgress.error }}
          </p>
        </section>
      </section>

      <section class="panel p-4">
        <div class="mb-3 flex items-center justify-between">
          <p class="text-xs font-semibold text-slate-700">执行步骤</p>
          <span class="text-[11px] text-slate-400">
            最新 Run · {{ latestRun ? shortId(latestRun.run_id, 10) : '尚未创建' }}
          </span>
        </div>
        <StepTimeline :steps="timelineSteps" />

        <div v-if="outputJson" class="mt-4 border-t border-slate-100 pt-3">
          <p class="mb-1.5 text-xs font-semibold text-slate-600">执行输出</p>
          <pre class="max-h-72 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300">{{ outputJson }}</pre>
        </div>

        <div v-if="task.runs.length > 1" class="mt-4 space-y-2 border-t border-slate-100 pt-3">
          <p class="text-[11px] font-medium text-slate-500">历史 Run</p>
          <div
            v-for="run in task.runs.filter((item) => item.run_id !== latestRun?.run_id)"
            :key="run.run_id"
            class="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px] text-slate-500"
          >
            <span class="font-mono">{{ shortId(run.run_id, 10) }}</span>
            <span class="chip border" :class="toneClass(statusTone(run.status))">
              {{ statusLabel(run.status) }}
            </span>
            <span>{{ run.model_profile }}</span>
            <span v-if="run.retry_count">重试 {{ run.retry_count }} 次</span>
            <span v-if="run.error_type" class="text-rose-600">{{ run.error_type }}</span>
            <span class="ml-auto">{{ formatDateTime(run.started_at) }}</span>
          </div>
        </div>
      </section>

      <div class="grid gap-4 xl:grid-cols-2">
        <section class="panel p-4">
          <div class="mb-3 flex items-center justify-between">
            <p class="text-xs font-semibold text-slate-700">实时事件</p>
            <span
              class="chip border"
              :class="
                streamState === 'open'
                  ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                  : 'border-slate-200 bg-slate-100 text-slate-500'
              "
            >
              <span
                class="h-1.5 w-1.5 rounded-full"
                :class="streamState === 'open' ? 'animate-pulse-soft bg-emerald-500' : 'bg-slate-400'"
              />
              {{ streamLabel }}
            </span>
          </div>

          <div v-if="!liveEvents.length" class="rounded-lg border border-dashed border-slate-300 px-3 py-8 text-center text-xs text-slate-400">
            {{ isActive ? '等待事件流推送…' : '任务已结束或未订阅' }}
          </div>
          <ul v-else class="max-h-72 space-y-1 overflow-y-auto">
            <li
              v-for="item in liveEvents"
              :key="`${item.seq}-${item.event}`"
              class="flex items-start gap-2 rounded-md px-2 py-1.5 text-[11px] odd:bg-slate-50"
            >
              <span class="w-10 shrink-0 font-mono text-slate-400">#{{ item.seq }}</span>
              <span class="flex-1 text-slate-600">{{ item.text }}</span>
              <span class="shrink-0 text-slate-400">
                {{ new Date(item.at).toLocaleTimeString('zh-CN', { hour12: false }) }}
              </span>
            </li>
          </ul>
        </section>

        <section class="panel p-4">
          <div class="mb-3 flex items-center justify-between">
            <p class="text-xs font-semibold text-slate-700">产物</p>
            <span class="text-[11px] text-slate-400">{{ artifactItems.length }} 个</span>
          </div>
          <div
            v-if="!artifactItems.length"
            class="rounded-lg border border-dashed border-slate-300 px-3 py-8 text-center text-xs text-slate-400"
          >
            暂无产物
          </div>
          <ul v-else class="space-y-1.5">
            <li
              v-for="item in artifactItems"
              :key="item.artifact_id"
              class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-[11px] text-slate-600"
            >
              <div class="flex items-center gap-2">
                <AppIcon name="database" :size="14" class="text-slate-400" />
                <span class="font-mono">{{ shortId(item.artifact_id, 14) }}</span>
                <span class="chip bg-white text-slate-500">{{ item.kind }}</span>
                <span class="text-slate-400">{{ artifactSize(item.size) }}</span>
                <span class="ml-auto flex items-center gap-1">
                  <button
                    class="rounded px-2 py-0.5 text-indigo-600 hover:bg-indigo-50"
                    @click="preview(item)"
                  >预览</button>
                  <button
                    class="rounded px-2 py-0.5 text-indigo-600 hover:bg-indigo-50"
                    :disabled="downloadingId === item.artifact_id"
                    @click="download(item)"
                  >{{ downloadingId === item.artifact_id ? '下载中…' : '下载' }}</button>
                </span>
              </div>
              <p class="mt-1 pl-5 text-[10px] text-slate-400">
                {{ formatDateTime(item.created_at) }} · Run {{ shortId(item.run_id, 8) }}
              </p>
            </li>
          </ul>

          <details class="mt-4">
            <summary class="cursor-pointer text-[11px] font-medium text-slate-500 hover:text-slate-700">
              任务输入参数
            </summary>
            <pre class="mt-2 max-h-56 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300">{{ JSON.stringify(task.input, null, 2) }}</pre>
          </details>

          <div v-if="latestRun" class="mt-3 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-slate-400">
            <span>模型：{{ latestRun.model_profile }}</span>
            <span>版本：{{ latestRun.agent_version }}</span>
            <span>开始于：{{ formatDateTime(latestRun.started_at) }}</span>
          </div>
        </section>
      </div>

      <!-- P1：批处理台账 -->
      <section v-if="batchSummary.total > 0" class="panel p-4">
        <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <p class="text-xs font-semibold text-slate-700">批处理条目</p>
            <span class="chip bg-slate-100 text-slate-600">共 {{ batchSummary.total }}</span>
            <span class="chip bg-emerald-50 text-emerald-700">完成 {{ batchSummary.done }}</span>
            <span class="chip bg-rose-50 text-rose-700">失败 {{ batchSummary.failed }}</span>
            <span class="chip bg-slate-100 text-slate-500">待处理 {{ batchSummary.pending }}</span>
          </div>
          <div class="flex items-center gap-2">
            <NSelect
              v-model:value="batchStatus"
              size="tiny"
              class="w-28"
              :options="[
                { label: '全部状态', value: '' },
                { label: '待处理', value: 'pending' },
                { label: '完成', value: 'done' },
                { label: '失败', value: 'failed' },
                { label: '跳过', value: 'skipped' },
              ]"
              @update:value="batchOffset = 0"
            />
            <NButton
              v-if="batchSummary.failed > 0 && !isCancellable"
              size="tiny"
              secondary
              type="error"
              :loading="retryBatchMut.isPending.value"
              @click="retryFailed"
            >重试全部失败项</NButton>
          </div>
        </div>

        <div class="max-h-80 overflow-auto rounded-lg border border-slate-200">
          <table class="w-full text-[11px]">
            <thead class="sticky top-0 bg-slate-50 text-left text-slate-500">
              <tr>
                <th class="px-3 py-2">条目</th>
                <th class="px-3 py-2">状态</th>
                <th class="px-3 py-2">错误 / 输出</th>
                <th class="px-3 py-2">重试</th>
                <th class="px-3 py-2 text-right">操作</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              <tr v-for="item in batchItems" :key="item.id" class="hover:bg-slate-50">
                <td class="max-w-[220px] truncate px-3 py-2 font-mono text-slate-600" :title="item.item_key">
                  {{ item.item_key }}
                </td>
                <td class="px-3 py-2">
                  <span class="chip border" :class="toneClass(statusTone(item.status))">
                    {{ statusLabel(item.status) }}
                  </span>
                </td>
                <td class="max-w-[360px] truncate px-3 py-2" :title="item.error || item.output_json">
                  <span v-if="item.error" class="text-rose-600">{{ item.error }}</span>
                  <span v-else class="text-slate-500">{{ item.output_json || '—' }}</span>
                </td>
                <td class="px-3 py-2 text-slate-500">{{ item.retry_count }}</td>
                <td class="px-3 py-2 text-right">
                  <button
                    v-if="item.status === 'failed' && !isCancellable"
                    class="rounded px-2 py-0.5 text-rose-600 hover:bg-rose-50"
                    @click="retryItem(item.item_key)"
                  >重试</button>
                </td>
              </tr>
              <tr v-if="!batchItems.length">
                <td colspan="5" class="px-3 py-6 text-center text-slate-400">当前筛选下没有条目</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="batchQuery.data.value && batchQuery.data.value.total > 50" class="mt-2 flex justify-end gap-2">
          <NButton size="tiny" secondary :disabled="batchOffset === 0" @click="batchOffset = Math.max(0, batchOffset - 50)">上一页</NButton>
          <NButton
            size="tiny"
            secondary
            :disabled="batchOffset + 50 >= batchQuery.data.value.total"
            @click="batchOffset += 50"
          >下一页</NButton>
        </div>
      </section>
    </div>

    <NModal
      :show="Boolean(previewArtifact)"
      preset="card"
      :title="previewArtifact ? `产物预览 · ${previewArtifact.kind}` : '产物预览'"
      :style="{ width: '760px', maxWidth: '94vw' }"
      @update:show="(value: boolean) => { if (!value) previewArtifact = null }"
    >
      <div v-if="previewLoading" class="py-8 text-center text-xs text-slate-400">加载中…</div>
      <pre
        v-else
        class="max-h-[60vh] overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300"
      >{{ previewArtifact?.preview || '该产物不是可预览的文本内容，请直接下载。' }}</pre>
    </NModal>
  </div>
</template>
