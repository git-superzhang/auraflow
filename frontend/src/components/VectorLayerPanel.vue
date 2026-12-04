<script setup lang="ts">
/**
 * 向量层配置页：租户/task、路由日志、人工纠正、黑名单、健康度 5 个 tab。
 * 依赖: @/api/queries/vector 与 AppIcon；单账号使用，无权限控制。
 * 关系: 对应 backend/app/api/routes/vector_admin.py 的 /api/vector/*。
 */
import { computed, defineAsyncComponent, onMounted, reactive, ref } from 'vue'
import { NButton, NCheckbox, NModal, NSelect, NTooltip, useMessage } from 'naive-ui'

import { apiPath, describeError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import {
  vectorApi,
  type BlacklistEntry,
  type HealthResponse,
  type RouteLogItem,
  type TaskInfo,
  type VectorStats,
} from '@/api/queries/vector'
import AppIcon from '@/components/AppIcon.vue'
const VectorMonitorPanel = defineAsyncComponent(() => import('@/components/VectorMonitorPanel.vue'))
const VectorParamsPanel = defineAsyncComponent(() => import('@/components/VectorParamsPanel.vue'))
const VectorQuarantinePanel = defineAsyncComponent(() => import('@/components/VectorQuarantinePanel.vue'))
const VectorSamplesPanel = defineAsyncComponent(() => import('@/components/VectorSamplesPanel.vue'))

type TabKey = 'tasks' | 'params' | 'samples' | 'quarantine' | 'logs' | 'blacklist' | 'health' | 'monitor'

const tabs: { key: TabKey; label: string }[] = [
  { key: 'tasks', label: '租户 / task' },
  { key: 'params', label: '参数配置' },
  { key: 'samples', label: '样本' },
  { key: 'quarantine', label: '人工纠正' },
  { key: 'logs', label: '路由日志' },
  { key: 'blacklist', label: '黑名单' },
  { key: 'health', label: '健康度' },
  { key: 'monitor', label: '监控' },
]

const tab = ref<TabKey>('tasks')
const error = ref('')
const busy = ref(false)
const messageApi = useMessage()
const authStore = useAuthStore()

const tasks = ref<TaskInfo[]>([])
const logs = ref<RouteLogItem[]>([])
const logTotal = ref(0)
const logOffset = ref(0)
const logTenant = ref('')
const logTask = ref('')
const logStage = ref('')
const logHit = ref('')
const logQuery = ref('')
const logSince = ref('')
const expandedLog = ref('')

const blacklist = ref<BlacklistEntry[]>([])
const blacklistForm = reactive<BlacklistEntry>({
  tenant: 'default',
  task: '',
  normalized: '',
  label: '',
})

const health = ref<HealthResponse | null>(null)
const stats = ref<VectorStats | null>(null)
const expandedTask = ref('')
const windows = reactive<Record<string, any>>({})
const taskForm = reactive({ task: '', tenant: 'default', labels: '', descriptions: '' })
const pageSize = 20

// 人工纠错反馈：标记误路由时可同步写入 protected 样本
const feedbackOpen = ref(false)
const feedbackRow = ref<RouteLogItem | null>(null)
const feedbackLabel = ref<string | null>(null)
const feedbackApplyOverride = ref(true)
const feedbackBusy = ref(false)
const replayBusy = ref(false)

const feedbackLabelOptions = computed(() => {
  const info = tasks.value.find((item) => item.task === feedbackRow.value?.task)
  return (info?.label_set ?? []).map((label) => ({ label, value: label }))
})

function applyUpdated(updated: RouteLogItem): void {
  const index = logs.value.findIndex((item) => item.id === updated.id)
  if (index >= 0) logs.value[index] = updated
}

function openFeedback(row: RouteLogItem): void {
  feedbackRow.value = row
  feedbackLabel.value = null
  feedbackApplyOverride.value = true
  feedbackOpen.value = true
}

async function submitFeedback(): Promise<void> {
  const row = feedbackRow.value
  const label = feedbackLabel.value
  if (!row || !label || feedbackBusy.value) return
  feedbackBusy.value = true
  try {
    applyUpdated(
      await vectorApi.feedback(row.id, {
        feedback: 'misrouted',
        correct_label: label,
        apply_override: feedbackApplyOverride.value,
      }),
    )
    feedbackOpen.value = false
    messageApi.success(feedbackApplyOverride.value ? '已标记误路由并写入纠错样本' : '已标记误路由')
  } catch (cause) {
    messageApi.error(describeError(cause))
  } finally {
    feedbackBusy.value = false
  }
}

async function clearFeedback(row: RouteLogItem): Promise<void> {
  try {
    applyUpdated(await vectorApi.feedback(row.id, { feedback: 'none' }))
  } catch (cause) {
    messageApi.error(describeError(cause))
  }
}

async function markCorrect(row: RouteLogItem): Promise<void> {
  try {
    applyUpdated(await vectorApi.feedback(row.id, { feedback: 'correct' }))
    messageApi.success('已标记为正确路由')
  } catch (cause) {
    messageApi.error(describeError(cause))
  }
}

async function replayLog(row: RouteLogItem): Promise<void> {
  if (replayBusy.value) return
  if (!window.confirm('重放会重新执行路由，可能产生新的样本/日志。确认继续？')) return
  replayBusy.value = true
  try {
    const result = await vectorApi.replay(row.id)
    messageApi.success(
      `重放结果：intent=${result.intent ?? '—'} · confidence=${Number(result.confidence ?? 0).toFixed(3)} · source=${result.source}`,
    )
  } catch (cause) {
    messageApi.error(describeError(cause))
  } finally {
    replayBusy.value = false
  }
}

async function run(action: () => Promise<void>): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy.value = false
  }
}

async function loadTasks(): Promise<void> {
  await run(async () => {
    tasks.value = await vectorApi.listTasks()
  })
}

async function loadLogs(): Promise<void> {
  await run(async () => {
    const page = await vectorApi.listLogs({
      tenant: logTenant.value,
      task: logTask.value,
      stage: logStage.value,
      hit: logHit.value === '' ? undefined : logHit.value === 'yes',
      q: logQuery.value,
      since: logSince.value,
      limit: pageSize,
      offset: logOffset.value,
    })
    logs.value = page.items
    logTotal.value = page.total
  })
}

async function exportLogsCsv(): Promise<void> {
  const params = new URLSearchParams()
  if (logTenant.value) params.set('tenant', logTenant.value)
  if (logTask.value) params.set('task', logTask.value)
  if (logStage.value) params.set('stage', logStage.value)
  try {
    const response = await fetch(apiPath(`/vector/logs/export?${params.toString()}`), {
      headers: { Authorization: `Bearer ${authStore.accessToken ?? ''}` },
    })
    if (!response.ok) throw new Error(`导出失败（HTTP ${response.status}）`)
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `vector_route_logs_${new Date().toISOString().slice(0, 10)}.csv`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } catch (err) {
    messageApi.error(err instanceof Error ? err.message : '导出失败')
  }
}

async function loadBlacklist(): Promise<void> {
  await run(async () => {
    blacklist.value = await vectorApi.listBlacklist()
  })
}

async function loadHealth(): Promise<void> {
  await run(async () => {
    health.value = await vectorApi.health()
    stats.value = await vectorApi.stats()
  })
}

function loadCurrent(): void {
  if (tab.value === 'tasks') void loadTasks()
  else if (tab.value === 'quarantine') return
  else if (tab.value === 'params' || tab.value === 'samples' || tab.value === 'monitor') return
  else if (tab.value === 'logs') void loadLogs()
  else if (tab.value === 'blacklist') void loadBlacklist()
  else void loadHealth()
}

async function refreshCurrent(): Promise<void> {
  if (tab.value === 'tasks') await loadTasks()
  else if (tab.value === 'logs') await loadLogs()
  else if (tab.value === 'blacklist') await loadBlacklist()
  else if (tab.value === 'health') await loadHealth()
  else if (tab.value === 'monitor') {
    messageApi.info('监控页每 30 秒自动刷新，可用页内刷新按钮')
    return
  } else {
    messageApi.info('请使用页内刷新按钮')
    return
  }
  if (!error.value) messageApi.success('已刷新')
}

function switchTab(next: TabKey): void {
  tab.value = next
  loadCurrent()
}

function addTask(): void {
  void run(async () => {
    const descriptions: Record<string, string> = {}
    for (const pair of taskForm.descriptions.split(',')) {
      const separator = pair.includes('：') ? '：' : ':'
      const index = pair.indexOf(separator)
      if (index <= 0) continue
      const name = pair.slice(0, index).trim()
      const text = pair.slice(index + 1).trim()
      if (name && text) descriptions[name] = text
    }
    await vectorApi.upsertTask({
      task: taskForm.task.trim(),
      tenant: taskForm.tenant.trim() || 'default',
      label_set: taskForm.labels
        .split(',')
        .map((item) => item.trim())
        .filter(Boolean),
      label_descriptions: descriptions,
    })
    taskForm.task = ''
    taskForm.labels = ''
    taskForm.descriptions = ''
    await loadTasks()
  })
}

function toggleTask(info: TaskInfo): void {
  void run(async () => {
    await vectorApi.toggleTask(info.task, !info.enabled)
    await loadTasks()
  })
}

function addBlacklist(): void {
  void run(async () => {
    await vectorApi.upsertBlacklist({
      tenant: blacklistForm.tenant.trim() || 'default',
      task: blacklistForm.task.trim(),
      normalized: blacklistForm.normalized.trim(),
      label: blacklistForm.label.trim(),
    })
    blacklistForm.normalized = ''
    blacklistForm.label = ''
    await loadBlacklist()
  })
}

function removeBlacklist(entry: BlacklistEntry): void {
  if (!window.confirm(`删除黑名单「${entry.normalized}」？`)) return
  void run(async () => {
    await vectorApi.deleteBlacklist(entry)
    await loadBlacklist()
  })
}

function reindex(): void {
  if (!window.confirm('重建索引会按 JSON 真相源全量重算，是否继续？')) return
  void run(async () => {
    await vectorApi.reindex()
    await loadHealth()
    await loadTasks()
  })
}

async function toggleTaskRow(info: TaskInfo): Promise<void> {
  if (expandedTask.value === info.task) {
    expandedTask.value = ''
    return
  }
  expandedTask.value = info.task
  if (!windows[info.task]) {
    await run(async () => {
      windows[info.task] = await vectorApi.taskWindow(info.task)
    })
  }
}

function resetTaskThreshold(info: TaskInfo): void {
  if (!window.confirm(`重置 ${info.task} 的阈值与滑窗？将恢复全局默认。`)) return
  void run(async () => {
    await vectorApi.resetThreshold(info.task)
    await loadTasks()
  })
}

function syncTest(info: TaskInfo): void {
  void run(async () => {
    await vectorApi.putParams({ 'vector.promote_test': true, 'vector.promote_target': info.task })
    window.alert(`已开启测试样本同步到 ${info.task}`)
  })
}

onMounted(() => {
  loadCurrent()
})

defineExpose({ refreshCurrent })
</script>

<template>
  <div class="space-y-3">
    <div class="flex flex-wrap items-center gap-2">
        <button
          v-for="item in tabs"
          :key="item.key"
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition"
          :class="tab === item.key ? 'bg-slate-900 text-white' : 'text-slate-500 hover:bg-slate-100'"
          @click="switchTab(item.key)"
        >
          <AppIcon name="database" :size="14" />
          {{ item.label }}
        </button>
        <button
          type="button"
          class="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
          :disabled="busy"
          @click="refreshCurrent"
        >
          <AppIcon name="refresh" :size="14" />
          刷新
        </button>
      </div>

      <p v-if="error" class="mb-3 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600">
        {{ error }}
      </p>

      <!-- tab 1: 租户 / task -->
      <section v-if="tab === 'tasks'" class="space-y-4">
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="mb-3 text-xs font-semibold text-slate-600">注册 task（仅标签空间隔离）</p>
          <div class="flex flex-wrap items-center gap-2">
            <input v-model="taskForm.task" placeholder="task 名称" class="input" />
            <input v-model="taskForm.tenant" placeholder="tenant" class="input" />
            <input v-model="taskForm.labels" placeholder="label 列表，逗号分隔" class="input flex-1" />
            <input
              v-model="taskForm.descriptions"
              placeholder="标签描述（可选）：label:描述, label2:描述"
              class="input flex-1"
            />
            <button type="button" class="btn-primary" :disabled="busy || !taskForm.task.trim()" @click="addTask">
              注册
            </button>
          </div>
        </div>

        <div class="overflow-x-auto rounded-xl border border-slate-200 bg-white">
          <table class="w-full min-w-[1180px] text-left text-xs">
            <thead class="whitespace-nowrap border-b border-slate-100 text-slate-400">
              <tr>
                <th class="px-4 py-3 font-medium">task</th>
                <th class="px-4 py-3 font-medium">tenant 隔离</th>
                <th class="px-4 py-3 font-medium">labels</th>
                <th class="px-4 py-3 font-medium">样本进度</th>
                <th class="px-4 py-3 font-medium">样本占比</th>
                <th class="px-4 py-3 font-medium">sim_th / gap_th</th>
                <th class="px-4 py-3 font-medium">conf_high</th>
                <th class="px-4 py-3 font-medium">抽样率</th>
                <th class="px-4 py-3 font-medium">隔离待处理</th>
                <th class="px-4 py-3 font-medium">观察期样本</th>
                <th class="px-4 py-3 font-medium">最近命中</th>
                <th class="px-4 py-3 font-medium">最近重算</th>
                <th class="px-4 py-3 font-medium">启用</th>
                <th class="px-4 py-3 font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="info in tasks" :key="info.task">
              <tr class="cursor-pointer border-b border-slate-50 last:border-0 hover:bg-slate-50" @click="toggleTaskRow(info)">
                <td class="px-4 py-3 font-medium text-slate-700">{{ info.task }}</td>
                <td class="px-4 py-3 text-slate-500">
                  <span class="inline-flex items-center gap-1">
                    {{ info.tenant }}
                    <span class="rounded bg-slate-100 px-1 py-0.5 text-[10px] text-slate-500">隔离</span>
                  </span>
                </td>
                <td class="max-w-[12rem] truncate px-4 py-3 text-slate-500" :title="info.label_set.join(', ')">{{ info.label_set.join(', ') }}</td>
                <td class="px-4 py-3 text-slate-500">
                  <div class="w-28">
                    <div class="h-1.5 overflow-hidden rounded-full bg-slate-100">
                      <div
                        class="h-full rounded-full"
                        :class="info.sample_count >= info.max_samples ? 'bg-rose-500' : info.sample_count / info.max_samples > 0.85 ? 'bg-amber-400' : 'bg-emerald-500'"
                        :style="{ width: `${Math.min(100, (info.sample_count / Math.max(1, info.max_samples)) * 100)}%` }"
                      />
                    </div>
                    <span class="text-[10px]">{{ info.sample_count }} / {{ info.max_samples }}
                      <span v-if="info.sample_count >= info.max_samples" class="text-rose-500">淘汰已触发</span>
                    </span>
                  </div>
                </td>
                <td class="px-4 py-3 text-slate-500">{{ ((info.sample_share ?? 0) * 100).toFixed(1) }}%</td>
                <td class="px-4 py-3 text-slate-500">
                  {{ info.sim_th.toFixed(3) }} / {{ info.gap_th.toFixed(3) }}
                </td>
                <td class="px-4 py-3 text-slate-500">{{ (info.conf_high ?? 0).toFixed(2) }}</td>
                <td class="px-4 py-3 text-slate-500">{{ ((info.recheck_rate ?? 0) * 100).toFixed(0) }}%</td>
                <td class="px-4 py-3 text-amber-600">{{ info.quarantined ?? 0 }}</td>
                <td class="px-4 py-3 text-slate-500">{{ info.observing ?? 0 }}</td>
                <td class="whitespace-nowrap px-4 py-3 text-slate-500">{{ info.last_hit_at ?? '—' }}</td>
                <td class="whitespace-nowrap px-4 py-3 text-slate-500">
                  {{ info.last_recalc_at ?? '未重算（冷态默认值）' }}
                  <p v-if="info.last_recalc_reason" class="text-[10px] text-slate-400">{{ info.last_recalc_reason }}</p>
                </td>
                <td class="whitespace-nowrap px-4 py-3">
                  <NTooltip placement="top" :delay="200">
                    <template #trigger>
                      <button
                        type="button"
                        class="whitespace-nowrap rounded-md px-2 py-1 text-xs"
                        :class="info.enabled ? 'bg-emerald-50 text-emerald-600' : 'bg-slate-100 text-slate-500'"
                        :disabled="busy"
                        @click="toggleTask(info)"
                      >
                        {{ info.enabled ? '已启用' : '已停用' }}
                      </button>
                    </template>
                    {{ info.enabled ? '点击停用：该 task 不再参与向量命中与样本回写' : '点击启用：该 task 恢复向量命中与样本回写' }}
                  </NTooltip>
                </td>
                <td class="px-4 py-3">
                  <div class="flex flex-nowrap items-center gap-1.5">
                    <NTooltip placement="top" :delay="200">
                      <template #trigger>
                        <button type="button" class="btn-ghost whitespace-nowrap" :disabled="busy" @click.stop="resetTaskThreshold(info)">重置阈值</button>
                      </template>
                      清空该 task 的 sim/gap 滑窗统计，阈值恢复全局默认（默认 0.83 / 0.06），用于阈值漂移或数据回退后重新学习
                    </NTooltip>
                    <NTooltip placement="top" :delay="200">
                      <template #trigger>
                        <button type="button" class="btn-ghost whitespace-nowrap" :disabled="busy" @click.stop="syncTest(info)">同步到线上租户</button>
                      </template>
                      将该 task 设为测试样本提升目标（写入 promote_test / promote_target）；后端自动同步逻辑尚未实现，当前仅落配置
                    </NTooltip>
                  </div>
                </td>
              </tr>
              <tr v-if="expandedTask === info.task" class="border-b border-slate-100 bg-slate-50/60">
                <td colspan="14" class="px-4 py-3">
                  <div v-if="windows[info.task]" class="grid gap-3 md:grid-cols-2">
                    <div class="text-[11px] text-slate-500">
                      <p class="mb-1 flex items-center gap-2 font-medium text-slate-600">
                        滑窗统计（{{ windows[info.task].window_size }} / {{ windows[info.task].window_capacity }} 条）
                        <span v-if="windows[info.task].cold" class="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-600">
                          冷态，使用默认值
                        </span>
                      </p>
                      <template v-if="windows[info.task].window_size > 0">
                        <p>sim 均值 {{ windows[info.task].sim.mean }} · 标准差 {{ windows[info.task].sim.std }} · P50 {{ windows[info.task].sim.p50 }} · P95 {{ windows[info.task].sim.p95 }}</p>
                        <p>gap 均值 {{ windows[info.task].gap.mean }} · 标准差 {{ windows[info.task].gap.std }} · P50 {{ windows[info.task].gap.p50 }} · P95 {{ windows[info.task].gap.p95 }}</p>
                      </template>
                      <p v-else class="text-slate-400">
                        暂无滑窗样本，当前使用默认阈值（冷态）。
                      </p>
                      <p class="mt-1 text-slate-400">
                        最近重算：{{ windows[info.task].last_recalc_at ?? '未重算（冷态默认值）' }}
                        <span v-if="windows[info.task].last_recalc_reason">（{{ windows[info.task].last_recalc_reason }}）</span>
                      </p>
                      <pre class="mt-1 overflow-auto rounded bg-white p-2 text-[10px] text-slate-500">{{ JSON.stringify(windows[info.task].params, null, 2) }}</pre>
                    </div>
                    <div>
                      <p class="mb-1 text-[11px] font-medium text-slate-600">近 500 样本 sim 分布</p>
                      <div v-if="windows[info.task].window_size > 0" class="flex h-24 items-end gap-1">
                        <div v-for="(count, index) in windows[info.task].histogram" :key="index" class="flex-1 rounded-t bg-sky-400" :style="{ height: `${Math.max(2, count * 4)}px` }" :title="`${(index / 10).toFixed(1)}~${((index + 1) / 10).toFixed(1)}: ${count}`" />
                      </div>
                      <p v-else class="rounded bg-white px-3 py-6 text-center text-[11px] text-slate-400">
                        暂无数据，采集满 {{ windows[info.task].window_capacity }} 条后展示分布
                      </p>
                    </div>
                  </div>
                </td>
              </tr>
              </template>
              <tr v-if="busy && tasks.length === 0">
                <td colspan="14" class="px-4 py-6">
                  <div class="animate-pulse space-y-2">
                    <div v-for="n in 4" :key="n" class="h-3 rounded bg-slate-100" />
                  </div>
                </td>
              </tr>
              <tr v-else-if="tasks.length === 0">
                <td colspan="14" class="px-4 py-8 text-center text-slate-400">暂无 task</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- tab 2: 参数配置 -->
      <Suspense v-else-if="tab === 'params'">
        <VectorParamsPanel :tasks="tasks" @refresh="loadTasks" />
        <template #fallback><p class="py-8 text-center text-xs text-slate-400">加载参数面板…</p></template>
      </Suspense>

      <!-- tab 3: 样本 -->
      <Suspense v-else-if="tab === 'samples'">
        <VectorSamplesPanel :tasks="tasks" />
        <template #fallback><p class="py-8 text-center text-xs text-slate-400">加载样本面板…</p></template>
      </Suspense>

      <!-- tab 4: 人工纠正（举报模式） -->
      <Suspense v-else-if="tab === 'quarantine'">
        <VectorQuarantinePanel :tasks="tasks" />
        <template #fallback><p class="py-8 text-center text-xs text-slate-400">加载纠正面板…</p></template>
      </Suspense>

      <!-- tab 5: 路由日志 -->
      <section v-else-if="tab === 'logs'" class="space-y-3">
        <div class="flex flex-wrap items-center gap-2">
          <input v-model="logTenant" placeholder="tenant" class="input w-36" @change="logOffset = 0; loadLogs()" />
          <input v-model="logTask" placeholder="task" class="input w-36" @change="logOffset = 0; loadLogs()" />
          <select v-model="logStage" class="input w-36" @change="logOffset = 0; loadLogs()">
            <option value="">全部 stage</option>
            <option value="blacklist">blacklist</option>
            <option value="vector">vector</option>
            <option value="decision">decision（决策模型）</option>
            <option value="generative">generative</option>
          </select>
          <select v-model="logHit" class="input w-28" @change="logOffset = 0; loadLogs()">
            <option value="">hit 全部</option>
            <option value="yes">仅命中</option>
            <option value="no">仅未命中</option>
          </select>
          <input v-model="logSince" type="datetime-local" class="input w-44" @change="logOffset = 0; loadLogs()" />
          <input v-model="logQuery" placeholder="文本搜索" class="input flex-1" @keyup.enter="logOffset = 0; loadLogs()" />
          <NButton size="small" @click="exportLogsCsv">导出 CSV</NButton>
        </div>
        <div class="overflow-x-auto rounded-xl border border-slate-200 bg-white">
          <table class="w-full text-left text-xs">
            <thead class="border-b border-slate-100 text-slate-400">
              <tr>
                <th class="px-3 py-3 font-medium">时间</th>
                <th class="px-3 py-3 font-medium">tenant</th>
                <th class="px-3 py-3 font-medium">task</th>
                <th class="px-3 py-3 font-medium">文本</th>
                <th class="px-3 py-3 font-medium">stage</th>
                <th class="px-3 py-3 font-medium">intent</th>
                <th class="px-3 py-3 font-medium">source</th>
                <th class="px-3 py-3 font-medium">top / gap</th>
                <th class="px-3 py-3 font-medium">阈值快照</th>
                <th class="px-3 py-3 font-medium">决策概率差</th>
                <th class="px-3 py-3 font-medium">候选数</th>
                <th class="px-3 py-3 font-medium">hit</th>
                <th class="px-3 py-3 font-medium">writeback</th>
                <th class="px-3 py-3 font-medium">反馈</th>
                <th class="px-3 py-3 font-medium">耗时</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="row in logs" :key="row.id">
                <tr class="cursor-pointer border-b border-slate-50 last:border-0 hover:bg-slate-50" @click="expandedLog = expandedLog === row.id ? '' : row.id">
                  <td class="whitespace-nowrap px-3 py-3 text-slate-500">{{ row.ts }}</td>
                  <td class="px-3 py-3 text-slate-700">{{ row.tenant }}</td>
                  <td class="px-3 py-3 text-slate-700">{{ row.task }}</td>
                  <td class="max-w-[16rem] truncate px-3 py-3 text-slate-600" :title="row.text">{{ row.text || '—' }}</td>
                  <td class="px-3 py-3 text-slate-700">{{ row.stage }}</td>
                  <td class="px-3 py-3 text-slate-700">{{ row.intent }}</td>
                  <td class="px-3 py-3 text-slate-500">{{ row.source }}</td>
                  <td class="px-3 py-3 text-slate-500">{{ row.top_sim.toFixed(3) }} / {{ row.gap.toFixed(3) }}</td>
                  <td class="px-3 py-3 text-slate-500">{{ row.sim_th.toFixed(3) }} / {{ row.gap_th.toFixed(3) }}</td>
                  <td class="px-3 py-3 text-slate-500">{{ row.d1router_gap.toFixed(3) }}</td>
                  <td class="px-3 py-3 text-slate-500">{{ row.candidate_count ?? 0 }}</td>
                  <td class="px-3 py-3" :class="row.hit ? 'text-emerald-600' : 'text-slate-400'">{{ row.hit ? 'hit' : 'miss' }}</td>
                  <td
                    class="px-3 py-3 text-slate-500"
                    :title="row.writeback ? '已回写' : `未回写原因：${row.writeback_reason || '未知'}`"
                  >
                    {{ row.writeback ? 'yes' : 'no' }}
                  </td>
                  <td class="px-3 py-3">
                    <div class="flex items-center gap-1.5 whitespace-nowrap">
                      <span
                        v-if="row.feedback === 'misrouted'"
                        class="rounded bg-rose-50 px-1.5 py-0.5 text-[10px] text-rose-600"
                        :title="`正确标签：${row.correct_label ?? '未填'}`"
                      >
                        误路由{{ row.correct_label ? ` · ${row.correct_label}` : '' }}
                      </span>
                      <span
                        v-else-if="row.feedback === 'correct'"
                        class="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-600"
                      >
                        正确
                      </span>
                      <button
                        v-else
                        type="button"
                        class="text-[10px] text-slate-500 hover:text-rose-600"
                        @click.stop="openFeedback(row)"
                      >
                        标记误路由
                      </button>
                      <button
                        v-if="row.feedback"
                        type="button"
                        class="text-[10px] text-slate-400 hover:text-slate-600"
                        @click.stop="clearFeedback(row)"
                      >
                        撤销
                      </button>
                      <button
                        v-if="!row.feedback"
                        type="button"
                        class="text-[10px] text-slate-500 hover:text-emerald-600"
                        @click.stop="markCorrect(row)"
                      >
                        标记正确
                      </button>
                      <button
                        type="button"
                        class="text-[10px] text-slate-500 hover:text-indigo-600"
                        :disabled="replayBusy"
                        @click.stop="replayLog(row)"
                      >
                        重放
                      </button>
                    </div>
                  </td>
                  <td class="px-3 py-3 text-slate-500">{{ row.elapsed_ms }}ms</td>
                </tr>
                <tr v-if="expandedLog === row.id" class="border-b border-slate-100 bg-slate-50/60">
                  <td colspan="15" class="px-4 py-3">
                    <p class="mb-2 text-[11px] text-slate-400">
                      tenant：<span class="text-slate-600">{{ row.tenant }}</span>
                      · task：<span class="text-slate-600">{{ row.task }}</span>
                      · candidate_count：<span class="text-slate-600">{{ row.candidate_count ?? 0 }}</span>
                      <span v-if="row.vector_error" class="text-rose-600">· 向量层异常：{{ row.vector_error }}</span>
                    </p>
                    <div class="grid gap-3 md:grid-cols-2">
                      <div>
                        <p class="mb-1 text-[11px] font-medium text-slate-500">probabilities 分布</p>
                        <div v-for="[label, value] in Object.entries(row.probabilities ?? {}).sort((a, b) => b[1] - a[1])" :key="label" class="mb-1 flex items-center gap-2 text-[11px]">
                          <span class="w-20 shrink-0 text-slate-500">{{ label }}</span>
                          <div class="h-1.5 flex-1 rounded bg-slate-200">
                            <div class="h-full rounded bg-sky-500" :style="{ width: `${Math.max(0, Math.min(100, value * 100))}%` }" />
                          </div>
                          <span class="w-12 text-right text-slate-400">{{ value.toFixed(3) }}</span>
                        </div>
                      </div>
                      <div>
                        <p class="mb-1 text-[11px] font-medium text-slate-500">各层耗时 / 轨迹</p>
                        <div v-for="(step, index) in row.trace ?? []" :key="`${step.stage}-${index}`" class="mb-1.5 text-[11px] text-slate-500">
                          <p>
                            {{ step.stage }} · {{ step.status }}
                            <span v-if="step.model"> · {{ step.model }}</span>
                            · {{ step.elapsed_ms ?? step.total_ms ?? 0 }}ms
                          </p>
                          <p v-if="step.embed_ms !== undefined || step.ann_ms !== undefined" class="text-[10px] text-slate-400">
                            embed {{ step.embed_ms ?? 0 }}ms + ann {{ step.ann_ms ?? 0 }}ms + 其他
                            {{ Math.max(0, (step.total_ms ?? 0) - (step.embed_ms ?? 0) - (step.ann_ms ?? 0)) }}ms
                            = {{ step.total_ms ?? 0 }}ms
                          </p>
                        </div>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
              <tr v-if="busy && logs.length === 0">
                <td colspan="15" class="px-4 py-6">
                  <div class="animate-pulse space-y-2">
                    <div v-for="n in 5" :key="n" class="h-3 rounded bg-slate-100" />
                  </div>
                </td>
              </tr>
              <tr v-else-if="logs.length === 0">
                <td colspan="15" class="px-4 py-8 text-center text-slate-400">暂无日志</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="flex items-center justify-end gap-2 text-xs text-slate-500">
          <span>共 {{ logTotal }} 条</span>
          <button type="button" class="btn-ghost" :disabled="busy || logOffset === 0" @click="logOffset = Math.max(0, logOffset - pageSize); loadLogs()">上一页</button>
          <button type="button" class="btn-ghost" :disabled="busy || logOffset + pageSize >= logTotal" @click="logOffset += pageSize; loadLogs()">下一页</button>
        </div>
      </section>

      <!-- tab 6: 黑名单 -->
      <section v-else-if="tab === 'blacklist'" class="space-y-4">
        <div class="rounded-xl border border-slate-200 bg-white p-4">
          <p class="mb-3 text-xs font-semibold text-slate-600">新增精确匹配</p>
          <div class="flex flex-wrap items-center gap-2">
            <input v-model="blacklistForm.tenant" placeholder="tenant" class="input" />
            <input v-model="blacklistForm.task" placeholder="task" class="input" />
            <input v-model="blacklistForm.normalized" placeholder="原始文本" class="input flex-1" />
            <input v-model="blacklistForm.label" placeholder="固定 label" class="input" />
            <button
              type="button"
              class="btn-primary"
              :disabled="busy || !blacklistForm.task || !blacklistForm.normalized || !blacklistForm.label"
              @click="addBlacklist"
            >
              添加
            </button>
          </div>
        </div>
        <div class="rounded-xl border border-slate-200 bg-white">
          <table class="w-full text-left text-xs">
            <thead class="border-b border-slate-100 text-slate-400">
              <tr>
                <th class="px-4 py-3 font-medium">tenant</th>
                <th class="px-4 py-3 font-medium">task</th>
                <th class="px-4 py-3 font-medium">文本</th>
                <th class="px-4 py-3 font-medium">label</th>
                <th class="px-4 py-3 font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="entry in blacklist" :key="`${entry.tenant}-${entry.task}-${entry.normalized}`" class="border-b border-slate-50 last:border-0">
                <td class="px-4 py-3 text-slate-500">{{ entry.tenant }}</td>
                <td class="px-4 py-3 text-slate-500">{{ entry.task }}</td>
                <td class="max-w-[20rem] truncate px-4 py-3 text-slate-700" :title="entry.normalized">{{ entry.normalized }}</td>
                <td class="px-4 py-3 text-slate-700">{{ entry.label }}</td>
                <td class="px-4 py-3">
                  <button
                    type="button"
                    class="rounded-md px-2 py-1 text-xs text-rose-500 hover:bg-rose-50"
                    :disabled="busy"
                    @click="removeBlacklist(entry)"
                  >
                    删除
                  </button>
                </td>
              </tr>
              <tr v-if="busy && blacklist.length === 0">
                <td colspan="5" class="px-4 py-6">
                  <div class="animate-pulse space-y-2">
                    <div v-for="n in 4" :key="n" class="h-3 rounded bg-slate-100" />
                  </div>
                </td>
              </tr>
              <tr v-else-if="blacklist.length === 0">
                <td colspan="5" class="px-4 py-8 text-center text-slate-400">暂无黑名单</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- tab 8: 监控 -->
      <Suspense v-else-if="tab === 'monitor'">
        <VectorMonitorPanel :tasks="tasks" />
        <template #fallback><p class="py-8 text-center text-xs text-slate-400">加载监控面板…</p></template>
      </Suspense>

      <!-- tab 7: 健康度 -->
      <section v-else class="space-y-4">
        <div class="grid grid-cols-2 gap-3 md:grid-cols-4">
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="text-[11px] text-slate-400">向量层命中率</p>
            <p class="mt-1 text-xl font-semibold text-slate-800">{{ ((stats?.hit_rate ?? 0) * 100).toFixed(1) }}%</p>
          </div>
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="text-[11px] text-slate-400">命中 p50</p>
            <p class="mt-1 text-xl font-semibold text-slate-800">{{ stats?.hit_p50_ms ?? 0 }}ms</p>
          </div>
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="text-[11px] text-slate-400">相比决策模型省下</p>
            <p class="mt-1 text-xl font-semibold text-emerald-600">{{ stats?.saved_ms_vs_d1router ?? 0 }}ms</p>
          </div>
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="text-[11px] text-slate-400">隔离待处理</p>
            <p class="mt-1 text-xl font-semibold" :class="(stats?.quarantine_pending ?? 0) > 0 ? 'text-amber-600' : 'text-slate-800'">
              {{ stats?.quarantine_pending ?? 0 }}
            </p>
          </div>
        </div>

        <div class="grid gap-3 md:grid-cols-2">
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="mb-2 text-xs font-semibold text-slate-600">命中率趋势（按天）</p>
            <div v-for="(bucket, day) in stats?.trend ?? {}" :key="day" class="mb-1.5 flex items-center gap-2 text-[11px]">
              <span class="w-20 shrink-0 text-slate-400">{{ day }}</span>
              <div class="flex h-2 flex-1 overflow-hidden rounded bg-slate-100">
                <div class="bg-sky-500" :style="{ width: `${(bucket.vector / Math.max(1, bucket.vector + bucket.d1router)) * 100}%` }" />
                <div class="bg-slate-300" :style="{ width: `${(bucket.d1router / Math.max(1, bucket.vector + bucket.d1router)) * 100}%` }" />
              </div>
              <span class="w-24 text-right text-slate-400">向量 {{ bucket.vector }} / 决策 {{ bucket.d1router }}</span>
            </div>
            <p v-if="!Object.keys(stats?.trend ?? {}).length" class="text-[11px] text-slate-400">暂无趋势数据</p>
          </div>
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="mb-2 text-xs font-semibold text-slate-600">索引构成</p>
            <div
              v-for="(count, source) in stats?.source_counts ?? {}"
              :key="source"
              class="flex justify-between text-[11px] text-slate-500"
            >
              <span>{{ source }}</span><span>{{ count }}</span>
            </div>
            <p
              v-if="!Object.keys(stats?.source_counts ?? {}).length"
              class="rounded bg-slate-50 px-3 py-6 text-center text-[11px] text-slate-400"
            >
              该租户/任务暂无样本
            </p>
            <p class="mt-2 border-t border-slate-100 pt-2 text-[11px] text-slate-400">
              近 7 天隔离 {{ stats?.quarantine_recent ?? 0 }} · 自动升级 {{ stats?.auto_promoted ?? 0 }}
            </p>
          </div>
        </div>

        <div
          v-if="(stats?.quarantine_recent ?? 0) > (stats?.quarantine_pending ?? 0) * 2"
          class="rounded-xl border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-700"
        >
          近 7 天隔离量明显偏高，建议检查决策模型或调整抽样率。
        </div>

        <div class="rounded-xl border border-slate-200 bg-white">
          <div class="flex items-center justify-between border-b border-slate-100 px-4 py-3">
            <p class="text-xs font-semibold text-slate-600">按 task 健康度</p>
            <button type="button" class="btn-ghost" :disabled="busy" @click="reindex">重建索引</button>
          </div>
          <table class="w-full text-left text-xs">
            <thead class="text-slate-400">
              <tr>
                <th class="px-4 py-3 font-medium">task</th>
                <th class="px-4 py-3 font-medium">样本</th>
                <th class="px-4 py-3 font-medium">protected</th>
                <th class="px-4 py-3 font-medium">active</th>
                <th class="px-4 py-3 font-medium">quarantined</th>
                <th class="px-4 py-3 font-medium">sim_th / gap_th</th>
                <th class="px-4 py-3 font-medium">最近重算</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in health?.tasks ?? []" :key="row.task" class="border-t border-slate-50">
                <td class="px-4 py-3 font-medium text-slate-700">{{ row.task }}</td>
                <td class="px-4 py-3 text-slate-500">{{ row.sample_count }}</td>
                <td class="px-4 py-3 text-slate-500">{{ row.protected }}</td>
                <td class="px-4 py-3 text-slate-500">{{ row.active }}</td>
                <td class="px-4 py-3 text-slate-500">{{ row.quarantined }}</td>
                <td class="px-4 py-3 text-slate-500">
                  {{ row.sim_th.toFixed(3) }} / {{ row.gap_th.toFixed(3) }}
                </td>
                <td class="px-4 py-3 text-slate-500">{{ row.last_recalc_at ?? '—' }}</td>
              </tr>
              <tr v-if="busy && !(health?.tasks ?? []).length">
                <td colspan="7" class="px-4 py-6">
                  <div class="animate-pulse space-y-2">
                    <div v-for="n in 4" :key="n" class="h-3 rounded bg-slate-100" />
                  </div>
                </td>
              </tr>
              <tr v-else-if="(health?.tasks ?? []).length === 0">
                <td colspan="7" class="px-4 py-8 text-center text-slate-400">暂无 task</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <NModal
        v-model:show="feedbackOpen"
        preset="card"
        title="标记误路由"
        style="width: 28rem"
        :bordered="false"
      >
        <div class="space-y-3">
          <p class="max-h-24 overflow-auto rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
            {{ feedbackRow?.text || '（无原文）' }}
          </p>
          <div>
            <p class="mb-1 text-[11px] text-slate-500">当前判定：{{ feedbackRow?.intent }}</p>
            <NSelect
              v-model:value="feedbackLabel"
              size="small"
              filterable
              placeholder="选择正确标签"
              :options="feedbackLabelOptions"
            />
          </div>
          <NCheckbox v-model:checked="feedbackApplyOverride">
            同时写入正确样本（protected，参与向量层学习）
          </NCheckbox>
          <div class="flex justify-end gap-2 pt-1">
            <NButton size="small" @click="feedbackOpen = false">取消</NButton>
            <NButton
              size="small"
              type="primary"
              :loading="feedbackBusy"
              :disabled="!feedbackLabel"
              @click="submitFeedback"
            >
              提交
            </NButton>
          </div>
        </div>
      </NModal>
  </div>
</template>

<style scoped>
.input {
  @apply h-8 rounded-lg border border-slate-200 bg-white px-2.5 text-xs text-slate-700 outline-none focus:border-slate-400;
}
.btn-primary {
  @apply h-8 rounded-lg bg-slate-900 px-3 text-xs font-medium text-white transition hover:bg-slate-700 disabled:opacity-40;
}
.btn-ghost {
  @apply h-8 rounded-lg border border-slate-200 bg-white px-3 text-xs text-slate-600 transition hover:bg-slate-50 disabled:opacity-40;
}
</style>
