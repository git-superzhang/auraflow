<script setup lang="ts">
/**
 * 路由配置页：向量层 / 决策层 / 租户 task 三个分区，左侧竖向目录 + 右侧独立滚动内容。
 * 依赖：/api/vector、/api/settings、/api/models（兜底模型选项）、/api/router/route。
 * 关系：模型管理仍在系统设置；本页只管路由链路与完整调用/执行流程。
 */
import { computed, defineAsyncComponent, onMounted, reactive, ref, watch } from 'vue'
import { NButton, NInput, NInputNumber, NModal, NSelect, NSwitch, useMessage } from 'naive-ui'

import { describeError } from '@/api/client'
import { useModelsQuery } from '@/api/queries/models'
import { useSettingsQuery, useUpdateSettingsMutation } from '@/api/queries/settings'
import { useKnowledgeEmbeddingPathsQuery } from '@/api/queries/documents'
import { vectorApi, type TaskInfo } from '@/api/queries/vector'
import type { AnchorBinding, RouteResult, RouterSettings } from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'
import SettingRow from '@/components/SettingRow.vue'
import SettingsLayout from '@/components/SettingsLayout.vue'
import SettingsSection from '@/components/SettingsSection.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import type { Tone } from '@/utils/format'

// 向量面板包含日志/样本/图表等较重依赖，按区域懒加载，避免拖住决策层首屏。
const VectorLayerPanel = defineAsyncComponent(
  () => import('@/components/VectorLayerPanel.vue'),
)
const RouterEvaluationPanel = defineAsyncComponent(
  () => import('@/components/settings/RouterEvaluationPanel.vue'),
)

const sections = [
  { id: 'vector', label: '向量层' },
  { id: 'decision', label: '决策层' },
  { id: 'task', label: '租户 / task' },
  { id: 'evaluation', label: '路由评测' },
]

const TEST_TASK = 'router_test'
const messageApi = useMessage()

const settingsQuery = useSettingsQuery()
const updateSettings = useUpdateSettingsMutation()
const modelsQuery = useModelsQuery()
const embeddingPathsQuery = useKnowledgeEmbeddingPathsQuery()

const routerForm = reactive<RouterSettings>({
  fallback_enabled: true,
  fallback_threshold: 0.5,
  fallback_timeout_s: 120,
})

// 三层模型绑定：直接编辑 model.xxx.primary
const modelForm = reactive<{
  decision: AnchorBinding
  reasoning: AnchorBinding
}>({
  decision: { primary: '', fallback: [] },
  reasoning: { primary: '', fallback: [] },
})

watch(
  () => settingsQuery.data.value?.current,
  (current) => {
    if (!current) return
    Object.assign(routerForm, current.router)
    modelForm.decision = { ...current.model.decision }
    modelForm.reasoning = { ...current.model.reasoning }
  },
  { immediate: true },
)

// ---- 模型下拉选项 ----
const MODEL_OPTIONS = computed(() => {
  const groups = modelsQuery.data.value?.groups ?? {}
  const items: { label: string; value: string; group: string; dim: number | null }[] = []
  for (const [group, cards] of Object.entries(groups)) {
    for (const card of cards) {
      if (card.profile_key) {
        items.push({
          label: `${card.profile_key} · ${card.name}`,
          value: card.profile_key,
          group,
          dim: card.dim,
        })
      }
    }
  }
  return items
})

const decisionOptions = computed(() =>
  MODEL_OPTIONS.value.filter((o) => o.group !== 'embedding'),
)
const reasoningOptions = computed(() =>
  MODEL_OPTIONS.value.filter((o) => o.group !== 'embedding'),
)
// 未配置提示：路由向量来自独立 properties，不能用知识入库锚点判断。
const allConfigured = computed(() =>
  [embeddingPathsQuery.data.value?.router_vector.model, modelForm.decision.primary, modelForm.reasoning.primary].every((m) => m),
)

// ---- 租户 / task：task / 标签 / 描述均由调用方注册 ----
const tasks = ref<TaskInfo[]>([])
const tasksLoading = ref(false)
const selectedTask = ref(TEST_TASK)

const selectedTaskInfo = computed(
  () => tasks.value.find((item) => item.task === selectedTask.value) ?? null,
)
const selectedTenant = computed(() => selectedTaskInfo.value?.tenant ?? 'default')

const taskOptions = computed(() =>
  tasks.value.map((item) => ({ label: `${item.task} · ${item.tenant}`, value: item.task })),
)

const labelRows = computed(() => {
  const info = selectedTaskInfo.value
  if (!info) return []
  return info.label_set.map((name) => ({
    name,
    description: info.label_descriptions?.[name] ?? '',
  }))
})

const labelEditOpen = ref(false)
const labelEditText = ref('')
const descriptionEditText = ref('')
const labelSaving = ref(false)

function openLabelEdit(): void {
  const info = selectedTaskInfo.value
  if (!info) return
  labelEditText.value = info.label_set.join('\n')
  descriptionEditText.value = JSON.stringify(info.label_descriptions ?? {}, null, 2)
  labelEditOpen.value = true
}

async function saveLabelEdit(): Promise<void> {
  const info = selectedTaskInfo.value
  if (!info || labelSaving.value) return
  const labelSet = labelEditText.value
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
  if (!labelSet.length) {
    messageApi.error('至少保留一个标签')
    return
  }
  let descriptions: Record<string, string> = {}
  try {
    const parsed = JSON.parse(descriptionEditText.value || '{}')
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      descriptions = parsed as Record<string, string>
    }
  } catch {
    messageApi.error('描述必须是合法 JSON 对象')
    return
  }
  labelSaving.value = true
  try {
    await vectorApi.upsertTask({
      task: info.task,
      tenant: info.tenant,
      label_set: labelSet,
      label_descriptions: descriptions,
    })
    labelEditOpen.value = false
    messageApi.success('task 标签与描述已更新（历史 route_log 不受影响）')
    await loadTasks()
  } catch (cause) {
    messageApi.error(describeError(cause))
  } finally {
    labelSaving.value = false
  }
}

const definitionExample = computed(() => {  const info = selectedTaskInfo.value
  if (!info) return '// 先注册 task 后再调用'
  return JSON.stringify(
    {
      task: info.task,
      tenant: info.tenant,
      label_set: info.label_set,
      label_descriptions: info.label_descriptions,
    },
    null,
    2,
  )
})

const testState = ref('解释一下 Ollama 的 keep_alive 参数作用')
const testLoading = ref(false)
const testError = ref('')
const testResult = ref<RouteResult | null>(null)

const testProbabilities = computed(() =>
  Object.entries(testResult.value?.probabilities ?? {}).sort((a, b) => b[1] - a[1]),
)

const routeExample = computed(() => {
  const state = testState.value.replace(/'/g, "'\\''")
  const payload = JSON.stringify({ state, task: selectedTask.value })
  return (
    `curl -X POST ${window.location.origin}/api/router/route \\\n` +
    '  -H "Authorization: Bearer <ACCESS_TOKEN>" \\\n' +
    '  -H "Content-Type: application/json" \\\n' +
    `  -d '${payload}'`
  )
})

function sourceLabel(source: string): string {
  const labels: Record<string, string> = {
    blacklist: '黑名单命中',
    vector: '向量层命中',
    decision: '决策模型',
    generative: '兜底复核',
  }
  return labels[source] ?? source
}

function stageLabel(stage: string): string {
  const labels: Record<string, string> = {
    blacklist: '⓪ 黑名单精确匹配',
    vector_layer: '① 向量层检索',
    decision: '② 决策模型意图识别',
    policy: '③ 兜底策略判定',
    generative_fallback: '④ 兜底复核模型',
  }
  return labels[stage] ?? stage
}

function missReasonLabel(reason: string): string {
  const labels: Record<string, string> = {
    no_candidate: '无候选样本',
    single_candidate_below_margin: '单候选未达安全余量',
    below_sim: '相似度低于阈值',
    below_gap: 'top2 差距不足',
  }
  return labels[reason] ?? reason
}

function traceStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    ok: '成功',
    error: '失败',
    skipped: '跳过',
    running: '执行中',
  }
  return labels[status] ?? status
}

function traceStatusTone(status: string): Tone {
  switch (status) {
    case 'ok':
      return 'emerald'
    case 'error':
      return 'rose'
    case 'skipped':
      return 'slate'
    default:
      return 'sky'
  }
}

function formatNumber(value: number | undefined, digits = 3): string {
  return typeof value === 'number' ? value.toFixed(digits) : '-'
}

function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

async function loadTasks(): Promise<void> {
  tasksLoading.value = true
  try {
    tasks.value = await vectorApi.listTasks()
    if (!tasks.value.some((item) => item.task === selectedTask.value)) {
      selectedTask.value = tasks.value[0]?.task ?? TEST_TASK
    }
  } catch (cause) {
    messageApi.error(describeError(cause))
  } finally {
    tasksLoading.value = false
  }
}

async function copyText(value: string, tip: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value)
    messageApi.success(tip)
  } catch {
    messageApi.error('复制失败，请手动选择复制')
  }
}

async function saveRouterSettings(): Promise<void> {
  const current = settingsQuery.data.value?.current
  if (!current) return
  const payload = {
    ...current,
    router: { ...routerForm },
    model: {
      ...current.model,
      decision: { ...modelForm.decision },
      reasoning: { ...modelForm.reasoning },
      // 不显式改写 knowledge ingest / query / router_vector 任一路径。
    },
  }
  try {
    await updateSettings.mutateAsync({ payload })
    messageApi.success('三层路由配置已保存')
  } catch (cause: any) {
    const details = cause?.response?.data?.error?.details
      ?? cause?.response?.data?.detail?.details
      ?? cause?.details
    if (details?.action === 'reembed_first') {
      messageApi.error('知识向量空间不兼容：请先在知识库完成目标模型全量重嵌；此确认不能绕过 409。')
      return
    }
    if (details?.action === 'confirm_reembed') {
      const ok = window.confirm(
        `知识入库模型维度变更：${details.current_embedding}（${details.current_dim} 维）→ ${details.target_embedding}（${details.target_dim} 维）\n\n` +
        '当前没有可用旧向量；确认仅保存配置，不会自动重嵌。是否继续？',
      )
      if (!ok) return
      try {
        await updateSettings.mutateAsync({ payload, confirm_reembed: true })
        messageApi.success('配置已保存；未执行自动重嵌')
      } catch (retry) {
        messageApi.error(describeError(retry))
      }
      return
    }
    messageApi.error(describeError(cause))
  }
}

async function runRouteTest(): Promise<void> {
  const state = testState.value.trim()
  if (!state || testLoading.value) return
  testLoading.value = true
  testError.value = ''
  testResult.value = null
  try {
    // 下拉框选择的 (tenant, task) 真正传入测试请求，样本与线上隔离
    testResult.value = await vectorApi.testRoute({
      state,
      task: selectedTask.value,
      tenant: selectedTenant.value,
    })
  } catch (cause) {
    testError.value = describeError(cause)
  } finally {
    testLoading.value = false
  }
}

onMounted(() => {
  void loadTasks()
})
</script>

<template>
  <SettingsLayout :sections="sections">
    <!-- 向量层 -->
    <section data-section="vector" class="scroll-mt-4">
      <div class="mb-2">
        <h2 class="text-sm font-semibold text-slate-900">向量层</h2>
        <p class="mt-0.5 text-xs text-slate-400">
          样本检索 · 阈值自适应 · 黑名单与健康度 · 未命中静默降级 decision
        </p>
      </div>
      <Suspense>
        <VectorLayerPanel />
        <template #fallback>
          <div class="rounded-xl border border-slate-200 bg-white px-4 py-8 text-center text-xs text-slate-400">
            正在加载向量层面板…
          </div>
        </template>
      </Suspense>
    </section>

    <!-- 决策层 -->
    <SettingsSection
      id="decision"
      title="决策层"
      description="决策式意图识别 · 低置信或失败时调用 reasoning 模型做兜底复核 · 模型管理见「系统设置」"
    >
      <template #actions>
        <NButton
          size="small"
          type="primary"
          :loading="updateSettings.isPending.value"
          :disabled="!settingsQuery.data.value"
          @click="saveRouterSettings"
        >
          保存
        </NButton>
      </template>

      <div class="flex flex-wrap items-center gap-1.5 border-b border-slate-100 bg-slate-50/60 px-4 py-2.5 text-[11px]">
        <StatusBadge label="黑名单" tone="slate" />
        <span class="text-slate-300">→</span>
        <StatusBadge label="向量层" tone="sky" />
        <span class="text-slate-300">→</span>
        <StatusBadge label="决策模型" tone="violet" />
        <span class="text-slate-300">→</span>
        <StatusBadge label="reasoning 兜底复核" tone="amber" />
        <span class="ml-auto text-slate-400">命中即短路，未命中逐级降级</span>
      </div>

      <div class="divide-y divide-slate-100">
        <SettingRow title="① 路由向量模型（独立只读来源）" :description="`vector.embedding_model + vector.dim；当前 ${embeddingPathsQuery.data.value?.router_vector.model || '未配置'} / ${embeddingPathsQuery.data.value?.router_vector.dim || '?'} 维。与知识入库/检索配置分离，API 不会在此改写其他路径`">
          <span class="rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-600">
            {{ embeddingPathsQuery.data.value?.router_vector.model || '未配置' }}
          </span>
        </SettingRow>
        <SettingRow title="② 决策模型（decision 锚点）" description="任何 Provider 上的任何模型均可，后端自动选最优协议">
          <NSelect
            v-model:value="modelForm.decision.primary"
            size="small"
            filterable
            :clearable="true"
            placeholder="选择决策模型"
            :options="[
              { label: '（未配置）', value: '' },
              ...decisionOptions,
            ]"
            style="width: 20rem"
          />
        </SettingRow>
        <SettingRow title="③ 兜底复核模型（reasoning 锚点）" description="低置信或决策失败时调用此模型重新判定">
          <NSelect
            v-model:value="modelForm.reasoning.primary"
            size="small"
            filterable
            :clearable="true"
            placeholder="选择兜底模型"
            :options="[
              { label: '（未配置）', value: '' },
              ...reasoningOptions,
            ]"
            style="width: 20rem"
          />
        </SettingRow>
        <SettingRow title="低置信兜底" description="置信度不足时调用 reasoning 模型重新判定">
          <NSwitch v-model:value="routerForm.fallback_enabled" />
        </SettingRow>
        <SettingRow title="置信度阈值" description="决策模型置信度低于该值触发兜底">
          <NInputNumber
            v-model:value="routerForm.fallback_threshold"
            size="small"
            :min="0"
            :max="1"
            :step="0.05"
            style="width: 8rem"
          />
        </SettingRow>
        <SettingRow title="兜底超时" description="reasoning 模型单次调用超时（秒）">
          <NInputNumber
            v-model:value="routerForm.fallback_timeout_s"
            size="small"
            :min="1"
            :max="600"
            style="width: 8rem"
          />
        </SettingRow>
      </div>

      <p
        v-if="!allConfigured"
        class="mt-2 border-t border-slate-100 px-4 py-2.5 text-[11px] text-amber-600"
      >
        路由向量、decision 或 reasoning 未配置时，对应阶段自动跳过。
        路由向量使用 vector.properties；知识入库锚点不会替代该配置。
      </p>

      <p v-if="settingsQuery.error.value" class="border-t border-slate-100 px-4 py-2.5 text-[11px] text-rose-500">
        {{ describeError(settingsQuery.error.value) }}
      </p>
    </SettingsSection>

    <!-- 租户 / task -->
    <section data-section="task" class="scroll-mt-4">
      <div class="mb-2 flex items-start justify-between gap-3">
        <div class="min-w-0">
          <h2 class="text-sm font-semibold text-slate-900">租户 / task</h2>
          <p class="mt-0.5 text-xs text-slate-400">
            标签与描述由调用方注册 · 当前测试租户：{{ selectedTenant }} · 样本与线上隔离
          </p>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <NSelect
            v-model:value="selectedTask"
            size="small"
            filterable
            :options="taskOptions"
            style="width: 13rem"
          />
          <NButton size="small" quaternary :loading="tasksLoading" @click="loadTasks">
            <template #icon>
              <AppIcon name="refresh" :size="14" />
            </template>
            刷新
          </NButton>
        </div>
      </div>

      <div class="space-y-4">
        <!-- 调用约定 -->
        <div class="overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div class="grid gap-4 border-b border-slate-100 p-4 xl:grid-cols-2">
            <div>
              <div class="mb-1.5 flex items-center justify-between">
                <p class="flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                  ① 注册 task（标签 / 描述由调用方决定）
                  <span class="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">json</span>
                </p>
                <NButton size="tiny" quaternary @click="copyText(definitionExample, '已复制 task 定义')">
                  复制
                </NButton>
              </div>
              <pre class="max-h-56 overflow-auto rounded-lg bg-slate-900 p-3 text-[11px] leading-5 text-slate-100">{{ definitionExample }}</pre>
            </div>
            <div>
              <div class="mb-1.5 flex items-center justify-between">
                <p class="flex items-center gap-1.5 text-[11px] font-medium text-slate-500">
                  ② 调用路由（state + task）
                  <span class="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">bash</span>
                </p>
                <NButton size="tiny" quaternary @click="copyText(routeExample, '已复制调用示例')">
                  复制
                </NButton>
              </div>
              <pre class="max-h-56 overflow-auto rounded-lg bg-slate-900 p-3 text-[11px] leading-5 text-slate-100">{{ routeExample }}</pre>
            </div>
          </div>

          <div v-if="selectedTaskInfo" class="px-4 py-3">
            <div class="mb-1.5 flex items-center justify-between">
              <p class="text-[11px] font-medium text-slate-500">当前 task 标签定义</p>
              <NButton size="tiny" quaternary @click="openLabelEdit">编辑标签 / 描述</NButton>
            </div>
            <div
              v-for="row in labelRows"
              :key="row.name"
              class="flex items-start gap-3 border-t border-slate-50 py-2 text-[11px] first:border-0"
            >
              <span class="w-24 shrink-0 font-medium text-slate-700">{{ row.name }}</span>
              <span class="text-slate-500">{{ row.description || '—' }}</span>
            </div>
          </div>
        </div>

        <!-- 在线测试 -->
        <div class="overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div class="border-b border-slate-100 px-4 py-3">
            <p class="text-sm font-semibold text-slate-800">在线测试</p>
            <p class="mt-0.5 text-xs text-slate-400">
              当前测试租户：{{ selectedTenant }} · task = {{ selectedTask }} · 样本与线上隔离
            </p>
          </div>
          <div class="p-4">
            <NInput
              v-model:value="testState"
              type="textarea"
              :autosize="{ minRows: 2, maxRows: 4 }"
              placeholder="输入用户原始问题"
            />
            <div class="mt-2 flex justify-end">
              <NButton size="small" type="primary" :loading="testLoading" @click="runRouteTest">
                发送测试
              </NButton>
            </div>

            <div
              v-if="testError"
              class="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
            >
              {{ testError }}
            </div>

            <div
              v-else-if="testResult"
              class="mt-3 space-y-2 rounded-lg border border-slate-200 bg-white px-3 py-2.5"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-lg font-semibold text-slate-900">{{ testResult.intent }}</span>
                <StatusBadge
                  :label="sourceLabel(testResult.source)"
                  :tone="testResult.source === 'generative' ? 'amber' : 'sky'"
                />
                <span class="text-[11px] text-slate-400">
                  {{ testResult.model }} · {{ testResult.elapsed_ms }}ms
                </span>
                <StatusBadge v-if="testResult.low_confidence" label="低置信触发兜底" tone="violet" />
                <StatusBadge v-if="testResult.fallback" label="路由失败默认 chat" tone="rose" />
              </div>
              <p class="text-xs text-slate-500">
                confidence {{ testResult.confidence.toFixed(3) }}
              </p>
              <div class="flex flex-wrap gap-1.5">
                <span
                  v-for="[label, value] in testProbabilities"
                  :key="label"
                  class="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[11px] text-slate-500"
                >
                  {{ label }} {{ value.toFixed(3) }}
                </span>
              </div>

              <!-- 完整执行流程：每个阶段的模型请求、原始返回与解析 -->
              <div v-if="testResult.trace.length" class="space-y-2 border-t border-slate-100 pt-2">
                <p class="text-[11px] font-medium text-slate-500">执行全流程</p>
                <details
                  v-for="(step, index) in testResult.trace"
                  :key="`${step.stage}-${index}`"
                  open
                  class="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2"
                >
                  <summary class="flex cursor-pointer flex-wrap items-center gap-2 text-[11px]">
                    <span class="font-semibold text-slate-700">{{ stageLabel(step.stage) }}</span>
                    <StatusBadge
                      :label="traceStatusLabel(step.status)"
                      :tone="traceStatusTone(step.status)"
                    />
                    <span v-if="step.model" class="text-slate-400">{{ step.model }}</span>
                    <span v-if="step.elapsed_ms !== undefined" class="text-slate-400">
                      {{ step.elapsed_ms }}ms
                    </span>
                    <span v-if="step.reason" class="text-slate-400">原因：{{ step.reason }}</span>
                  </summary>

                  <div class="mt-2 space-y-2">
                    <div
                      v-if="step.stage === 'policy'"
                      class="grid grid-cols-2 gap-x-4 gap-y-1 text-[11px] text-slate-500 sm:grid-cols-4"
                    >
                      <span>兜底开关：{{ step.enabled ? '开' : '关' }}</span>
                      <span>阈值：{{ formatNumber(step.threshold) }}</span>
                      <span>决策模型置信度：{{ formatNumber(step.observed_confidence) }}</span>
                      <span>触发兜底：{{ step.triggered ? '是' : '否' }}</span>
                    </div>

                    <div
                      v-if="step.stage === 'vector_layer'"
                      class="grid grid-cols-2 gap-x-4 gap-y-1 text-[11px] text-slate-500 sm:grid-cols-4"
                    >
                      <span>候选数：{{ step.candidate_count ?? 0 }}</span>
                      <span>top_sim：{{ formatNumber(step.top_sim) }}</span>
                      <span>gap：{{ formatNumber(step.gap) }}</span>
                      <span>阈值：{{ formatNumber(step.sim_th) }} / {{ formatNumber(step.gap_th) }}</span>
                      <span v-if="step.miss_reason" class="text-amber-600">
                        未命中原因：{{ missReasonLabel(step.miss_reason) }}
                      </span>
                    </div>

                    <div v-if="step.request !== undefined">
                      <p class="text-[10px] uppercase tracking-wide text-slate-400">请求</p>
                      <pre class="mt-1 max-h-56 overflow-auto rounded bg-slate-900 p-2 text-[10px] leading-5 text-slate-100">{{ prettyJson(step.request) }}</pre>
                    </div>

                    <div v-if="step.response !== undefined">
                      <p class="text-[10px] uppercase tracking-wide text-slate-400">原始响应</p>
                      <pre class="mt-1 max-h-56 overflow-auto rounded bg-slate-900 p-2 text-[10px] leading-5 text-slate-100">{{ prettyJson(step.response) }}</pre>
                    </div>

                    <div v-if="step.parsed !== undefined" class="text-[11px] text-slate-500">
                      解析结果：<code>{{ prettyJson(step.parsed) }}</code>
                    </div>

                    <div v-if="step.attempts?.length" class="space-y-2">
                      <div
                        v-for="attempt in step.attempts"
                        :key="attempt.attempt"
                        class="rounded border border-slate-200 bg-white px-2 py-1.5"
                      >
                        <p class="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                          <span class="font-medium text-slate-600">第 {{ attempt.attempt }} 次调用</span>
                          <span v-if="attempt.elapsed_ms !== undefined">{{ attempt.elapsed_ms }}ms</span>
                          <span v-if="attempt.error" class="text-rose-600">{{ attempt.error }}</span>
                        </p>
                        <template v-if="attempt.response">
                          <p class="mt-1 text-[10px] uppercase tracking-wide text-slate-400">模型原始返回</p>
                          <pre class="mt-1 max-h-40 overflow-auto rounded bg-slate-900 p-2 text-[10px] leading-5 text-slate-100">{{ attempt.response }}</pre>
                        </template>
                        <p v-if="attempt.thinking" class="mt-1 text-[10px] uppercase tracking-wide text-slate-400">思考字段</p>
                        <pre v-if="attempt.thinking" class="mt-1 max-h-40 overflow-auto rounded bg-slate-800 p-2 text-[10px] leading-5 text-slate-200">{{ attempt.thinking }}</pre>
                        <p v-if="attempt.parsed" class="mt-1 text-[11px] text-slate-500">
                          解析：<code>{{ prettyJson(attempt.parsed) }}</code>
                        </p>
                      </div>
                    </div>

                    <p v-if="step.error" class="text-[11px] text-rose-600">{{ step.error }}</p>
                  </div>
                </details>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 路由评测 -->
    <section data-section="evaluation" class="scroll-mt-4">
      <div class="mb-2">
        <h2 class="text-sm font-semibold text-slate-900">路由评测</h2>
        <p class="mt-0.5 text-xs text-slate-400">
          评测集管理 · 配置版本快照 · 灰度规则（shadow/percentage） · 影子日志
        </p>
      </div>
      <Suspense>
        <RouterEvaluationPanel />
        <template #fallback>
          <div class="rounded-xl border border-slate-200 bg-white px-4 py-8 text-center text-xs text-slate-400">
            正在加载路由评测面板…
          </div>
        </template>
      </Suspense>
    </section>

    <NModal
      v-model:show="labelEditOpen"
      preset="card"
      :title="`编辑 task 标签 · ${selectedTask}`"
      :style="{ width: '620px', maxWidth: '92vw' }"
    >
      <div class="space-y-3">
        <div>
          <p class="mb-1 text-[11px] font-medium text-slate-500">标签集合（逗号或换行分隔）</p>
          <NInput v-model:value="labelEditText" type="textarea" :autosize="{ minRows: 4, maxRows: 12 }" />
        </div>
        <div>
          <p class="mb-1 text-[11px] font-medium text-slate-500">标签描述（JSON 对象）</p>
          <NInput v-model:value="descriptionEditText" type="textarea" :autosize="{ minRows: 6, maxRows: 18 }" />
        </div>
        <p class="text-[10px] text-slate-400">
          标签集合变更不会改写历史 route_log；新请求按最新定义生成 criteria。
        </p>
      </div>
      <template #footer>
        <div class="flex justify-end gap-2">
          <NButton quaternary @click="labelEditOpen = false">取消</NButton>
          <NButton type="primary" :loading="labelSaving" @click="saveLabelEdit">保存</NButton>
        </div>
      </template>
    </NModal>
  </SettingsLayout>
</template>
