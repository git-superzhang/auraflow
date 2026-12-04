<script setup lang="ts">
/**
 * P8：编排（Workflow）管理页。
 * - 列表：NDataTable（名称 / key / 步骤数 / 失败策略 / 启用 / 更新时间 + 行操作）
 * - 新建与编辑抽屉：基本信息 + 步骤卡片（Agent、配置实例、input_map、condition、上下移）
 * - 运行弹窗：整体 input（JSON）
 * - 运行历史抽屉：run 步骤状态表 + 关联任务（存在 running 时 3s 轮询）
 */
import { computed, h, ref } from 'vue'
import {
  NButton,
  NDataTable,
  NDrawer,
  NDrawerContent,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NPopconfirm,
  NSelect,
  NSwitch,
  NTag,
  useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { RouterLink } from 'vue-router'

import { describeError } from '@/api/client'
import { useAgentConfigsQuery } from '@/api/queries/agentConfigs'
import { useAgentsQuery } from '@/api/queries/agents'
import {
  useCancelWorkflowRunMutation,
  useCreateWorkflowMutation,
  useDeleteWorkflowMutation,
  useRetryWorkflowRunMutation,
  useRunWorkflowMutation,
  useUpdateWorkflowMutation,
  useWorkflowQuery,
  useWorkflowRunsQuery,
  useWorkflowsQuery,
} from '@/api/queries/workflows'
import type {
  Workflow,
  WorkflowOnFailure,
  WorkflowStep,
  WorkflowStepDef,
  WorkflowStepType,
  WorkflowUpsertPayload,
  WorkflowRunTask,
} from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'
import { formatDateTime, shortId, statusLabel } from '@/utils/format'

const messageApi = useMessage()

const workflowsQuery = useWorkflowsQuery()
const agentsQuery = useAgentsQuery()
const configsQuery = useAgentConfigsQuery()

const createMutation = useCreateWorkflowMutation()
const updateMutation = useUpdateWorkflowMutation()
const deleteMutation = useDeleteWorkflowMutation()
const runMutation = useRunWorkflowMutation()

const rows = computed<Workflow[]>(() => workflowsQuery.data.value?.items ?? [])

/* ---------------- 展示辅助 ---------------- */

/** NTag 的 type 取值。 */
type TagType = 'default' | 'primary' | 'info' | 'success' | 'warning' | 'error'

const STEP_STATUS_LABELS: Record<string, string> = {
  succeeded: '成功',
  running: '运行中',
  skipped: '已跳过',
  failed: '失败',
  cancelled: '已取消',
  timeout: '超时',
}

function stepLabel(status: string): string {
  return STEP_STATUS_LABELS[status] ?? statusLabel(status)
}

function stepTagType(status: string): TagType {
  switch (status) {
    case 'succeeded':
      return 'success'
    case 'failed':
      return 'error'
    case 'running':
      return 'info'
    case 'skipped':
    case 'timeout':
      return 'warning'
    default:
      return 'default'
  }
}

/** run 状态与任务状态共用同一套着色。 */
function runTagType(status: string): TagType {
  switch (status) {
    case 'completed':
    case 'succeeded':
      return 'success'
    case 'failed':
      return 'error'
    case 'running':
      return 'info'
    case 'cancelled':
      return 'default'
    default:
      return 'default'
  }
}

const ON_FAILURE_LABELS: Record<string, string> = {
  stop: '失败停止',
  continue: '失败继续',
}

/** 后端运行时间戳为 epoch 秒。 */
function formatEpoch(value: number | null): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return new Date(value * 1000).toLocaleString('zh-CN', { hour12: false })
}

function runDuration(startedAt: number | null, finishedAt: number | null): string {
  if (typeof startedAt !== 'number' || typeof finishedAt !== 'number') return '进行中'
  return `${Math.max(0, finishedAt - startedAt).toFixed(1)}s`
}

/* ---------------- 编辑抽屉 ---------------- */

/** KV 编辑行（input_map 与 condition 共用）。 */
interface KvRow {
  key: string
  value: string
}

interface StepDraft {
  /** 步骤类型：agent 调用 Agent；python 执行内联代码 */
  step_type: WorkflowStepType
  agent_id: string
  /** python 步骤代码 */
  code: string
  config_id: string | null
  input_map: KvRow[]
  condition: KvRow[]
  /** P1：步骤级业务参数（JSON 文本，空=继承配置实例） */
  params_text: string
  /** P1：步骤级模型覆盖（JSON 文本，空=不覆盖） */
  model_overrides_text: string
}

interface WorkflowForm {
  name: string
  key: string
  description: string
  on_failure: WorkflowOnFailure
  timeout_s: number | null
  enabled: boolean
  steps: StepDraft[]
}

function emptyStep(): StepDraft {
  return {
    step_type: 'agent',
    agent_id: '',
    code: '',
    config_id: null,
    input_map: [{ key: '', value: '' }],
    condition: [],
    params_text: '',
    model_overrides_text: '',
  }
}

function emptyForm(): WorkflowForm {
  return {
    name: '',
    key: '',
    description: '',
    on_failure: 'stop',
    timeout_s: 600,
    enabled: true,
    steps: [emptyStep()],
  }
}

const editOpen = ref(false)
const editingId = ref<string | null>(null)
const loadingDetail = ref(false)
const formError = ref('')
const form = ref<WorkflowForm>(emptyForm())

/** 列表项不含 steps，编辑时按 id 取详情。 */
const detailQuery = useWorkflowQuery(editingId)

const onFailureOptions: { label: string; value: WorkflowOnFailure }[] = [
  { label: '失败即停止（stop）', value: 'stop' },
  { label: '失败继续执行（continue）', value: 'continue' },
]

const stepTypeOptions: { label: string; value: WorkflowStepType }[] = [
  { label: 'Agent', value: 'agent' },
  { label: 'Python 代码', value: 'python' },
]

const agentOptions = computed(() =>
  (agentsQuery.data.value?.items ?? []).map((agent) => ({
    label: agent.description ? `${agent.name} · ${agent.description}` : agent.name,
    value: agent.name,
  })),
)

/** 仅列出该 Agent 下的配置实例。 */
function configOptionsFor(agentId: string) {
  return (configsQuery.data.value?.items ?? [])
    .filter((config) => config.agent_id === agentId)
    .map((config) => ({ label: `${config.name}（${config.key}）`, value: config.id }))
}

function rowsFromRecord(record: Record<string, unknown> | null): KvRow[] {
  return Object.entries(record ?? {}).map(([key, value]) => ({
    key,
    value: typeof value === 'string' ? value : JSON.stringify(value),
  }))
}

function toStepDraft(step: WorkflowStep): StepDraft {
  return {
    step_type: step.step_type === 'python' ? 'python' : 'agent',
    agent_id: step.agent_id,
    code: step.code ?? '',
    config_id: step.config_id ?? null,
    input_map: rowsFromRecord(step.input_map),
    condition: rowsFromRecord(step.condition),
    params_text: Object.keys(step.params ?? {}).length ? JSON.stringify(step.params, null, 2) : '',
    model_overrides_text: step.model_overrides
      ? JSON.stringify(step.model_overrides, null, 2)
      : '',
  }
}

function openCreate(): void {
  editingId.value = null
  form.value = emptyForm()
  formError.value = ''
  editOpen.value = true
}

async function openEdit(row: Workflow): Promise<void> {
  editingId.value = row.id
  form.value = {
    name: row.name,
    key: row.key,
    description: row.description,
    on_failure: row.on_failure,
    timeout_s: row.timeout_s,
    enabled: row.enabled,
    steps: [],
  }
  formError.value = ''
  editOpen.value = true
  loadingDetail.value = true
  try {
    const result = await detailQuery.refetch()
    form.value.steps = (result.data?.steps ?? []).map(toStepDraft)
  } catch (error) {
    messageApi.error(describeError(error))
  } finally {
    loadingDetail.value = false
  }
}

function addStep(): void {
  form.value.steps.push(emptyStep())
}

function removeStep(index: number): void {
  form.value.steps.splice(index, 1)
}

function moveStep(index: number, delta: number): void {
  const steps = form.value.steps
  const target = index + delta
  if (target < 0 || target >= steps.length) return
  const [moved] = steps.splice(index, 1)
  if (moved) steps.splice(target, 0, moved)
}

function addRow(list: KvRow[]): void {
  list.push({ key: '', value: '' })
}

function removeRow(list: KvRow[], index: number): void {
  list.splice(index, 1)
}

/** 切换 Agent 时清空配置实例（避免残留其他 Agent 的 config_id）。 */
function onAgentChange(step: StepDraft, value: unknown): void {
  step.agent_id = typeof value === 'string' ? value : ''
  step.config_id = null
}

function onConfigChange(step: StepDraft, value: unknown): void {
  step.config_id = typeof value === 'string' ? value : null
}

function onStepTypeChange(step: StepDraft, value: unknown): void {
  step.step_type = value === 'python' ? 'python' : 'agent'
}

/** 期望值按字符串录入，提交时尝试 JSON.parse，失败则保留字符串。 */
function parseExpected(raw: string): unknown {
  const text = raw.trim()
  if (!text) return ''
  try {
    return JSON.parse(text)
  } catch {
    return raw
  }
}

/** 解析 JSON 对象文本；空文本返回 null，非对象抛错。 */
function parseObjectOrEmpty(text: string): Record<string, unknown> | null {
  const raw = text.trim()
  if (!raw) return null
  const parsed = JSON.parse(raw)
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    throw new Error('必须是 JSON 对象')
  }
  return parsed as Record<string, unknown>
}

function buildStepDef(step: StepDraft, index: number): WorkflowStepDef {
  const condition: Record<string, unknown> = {}
  for (const row of step.condition) {
    const path = row.key.trim()
    if (!path) continue
    condition[path] = parseExpected(row.value)
  }
  if (step.step_type === 'python') {
    return {
      seq: index + 1,
      step_type: 'python',
      code: step.code,
      condition: Object.keys(condition).length ? condition : null,
    }
  }
  const inputMap: Record<string, string> = {}
  for (const row of step.input_map) {
    const field = row.key.trim()
    if (!field) continue
    inputMap[field] = row.value.trim()
  }
  return {
    seq: index + 1,
    step_type: 'agent',
    agent_id: step.agent_id,
    config_id: step.config_id || null,
    input_map: inputMap,
    condition: Object.keys(condition).length ? condition : null,
    params: parseObjectOrEmpty(step.params_text) ?? {},
    model_overrides: parseObjectOrEmpty(step.model_overrides_text),
  }
}

function validateForm(): string {
  if (!form.value.name.trim()) return '请填写编排名称'
  if (!form.value.steps.length) return '至少需要 1 个步骤'
  for (let index = 0; index < form.value.steps.length; index += 1) {
    const step = form.value.steps[index]
    if (step.step_type === 'python') {
      if (!step.code.trim()) return `第 ${index + 1} 步（Python）缺少代码`
      continue
    }
    if (!step.agent_id) return `第 ${index + 1} 步未选择 Agent`
    try {
      parseObjectOrEmpty(step.params_text)
      parseObjectOrEmpty(step.model_overrides_text)
    } catch {
      return `第 ${index + 1} 步参数 JSON 非法（需为对象）`
    }
  }
  return ''
}

async function handleSave(): Promise<void> {
  formError.value = validateForm()
  if (formError.value) return
  const payload: WorkflowUpsertPayload = {
    key: form.value.key.trim() || undefined,
    name: form.value.name.trim(),
    description: form.value.description,
    enabled: form.value.enabled,
    on_failure: form.value.on_failure,
    timeout_s: form.value.timeout_s ?? 600,
    steps: form.value.steps.map(buildStepDef),
  }
  try {
    if (editingId.value) {
      await updateMutation.mutateAsync({ id: editingId.value, payload })
      messageApi.success('编排已保存')
    } else {
      const created = await createMutation.mutateAsync(payload)
      messageApi.success(`编排已创建（${created.key}）`)
    }
    editOpen.value = false
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

async function handleDelete(id: string): Promise<void> {
  try {
    await deleteMutation.mutateAsync(id)
    messageApi.success('编排已删除')
    if (runsTarget.value?.id === id) runsOpen.value = false
    if (editingId.value === id) editOpen.value = false
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

const columns = computed<DataTableColumns<Workflow>>(() => [
  {
    title: '名称',
    key: 'name',
    minWidth: 220,
    render: (row) =>
      h('div', { class: 'flex flex-col' }, [
        h('span', { class: 'font-medium text-slate-900' }, row.name),
        h('span', { class: 'font-mono text-[10px] text-slate-400' }, row.key),
      ]),
  },
  {
    title: '说明',
    key: 'description',
    minWidth: 180,
    render: (row) =>
      h('span', { class: 'line-clamp-2 text-xs text-slate-500' }, row.description || '—'),
  },
  {
    title: '步骤数',
    key: 'step_count',
    width: 84,
    render: (row) => h('span', { class: 'font-mono text-xs text-slate-600' }, String(row.step_count ?? '—')),
  },
  {
    title: '失败策略',
    key: 'on_failure',
    width: 104,
    render: (row) =>
      h(
        NTag,
        {
          size: 'small',
          bordered: false,
          type: row.on_failure === 'stop' ? 'warning' : 'default',
        },
        { default: () => ON_FAILURE_LABELS[row.on_failure] ?? row.on_failure },
      ),
  },
  {
    title: '超时',
    key: 'timeout_s',
    width: 84,
    render: (row) => h('span', { class: 'font-mono text-xs text-slate-600' }, `${row.timeout_s}s`),
  },
  {
    title: '状态',
    key: 'enabled',
    width: 84,
    render: (row) =>
      h(
        NTag,
        { size: 'small', bordered: false, type: row.enabled ? 'success' : 'default' },
        { default: () => (row.enabled ? '启用' : '停用') },
      ),
  },
  {
    title: '更新时间',
    key: 'updated_at',
    width: 150,
    render: (row) => h('span', { class: 'text-xs text-slate-500' }, formatDateTime(row.updated_at)),
  },
  {
    title: '操作',
    key: 'actions',
    width: 244,
    render: (row) =>
      h('div', { class: 'flex items-center justify-end gap-1' }, [
        h(
          NButton,
          { size: 'tiny', secondary: true, onClick: () => void openEdit(row) },
          { default: () => '编辑' },
        ),
        h(
          NButton,
          { size: 'tiny', secondary: true, type: 'primary', onClick: () => openRun(row) },
          { default: () => '运行' },
        ),
        h(
          NButton,
          { size: 'tiny', quaternary: true, onClick: () => openRuns(row) },
          { default: () => '历史' },
        ),
        h(
          NPopconfirm,
          { onPositiveClick: () => void handleDelete(row.id) },
          {
            trigger: () => h(NButton, { size: 'tiny', text: true, type: 'error' }, { default: () => '删除' }),
            default: () => '删除后不可恢复，确认删除该编排？',
          },
        ),
      ]),
  },
])

/* ---------------- 运行弹窗 ---------------- */

const runOpen = ref(false)
const runTarget = ref<Workflow | null>(null)
const runInput = ref('{}')
const runError = ref('')

function openRun(row: Workflow): void {
  runTarget.value = row
  runInput.value = '{}'
  runError.value = ''
  runOpen.value = true
}

async function handleRun(): Promise<void> {
  const target = runTarget.value
  if (!target) return
  let input: Record<string, unknown>
  try {
    const parsed: unknown = JSON.parse(runInput.value.trim() || '{}')
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('input 必须是一个 JSON 对象')
    }
    input = parsed as Record<string, unknown>
  } catch (error) {
    runError.value = describeError(error)
    return
  }
  try {
    const result = await runMutation.mutateAsync({ id: target.id, input })
    messageApi.success(`已启动运行：${result.run_id}`)
    runOpen.value = false
    openRuns(target)
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

/* ---------------- 运行历史抽屉 ---------------- */

const runsOpen = ref(false)
const runsTarget = ref<Workflow | null>(null)
const runsTargetId = computed<string | null>(() => runsTarget.value?.id ?? null)
const runStatusFilter = ref<string>('')
const runLimit = ref(50)
const runsQuery = useWorkflowRunsQuery(
  runsTargetId,
  runsOpen,
  computed(() => ({
    status: runStatusFilter.value || undefined,
    limit: runLimit.value,
  })),
)
const cancelRunMut = useCancelWorkflowRunMutation()
const retryRunMut = useRetryWorkflowRunMutation()

const runs = computed(() => runsQuery.data.value?.items ?? [])
const runTasks = computed(() => runsQuery.data.value?.tasks ?? [])
const runsTotal = computed(() => runsQuery.data.value?.total ?? runs.value.length)
const runsError = computed(() => (runsQuery.error.value ? describeError(runsQuery.error.value) : ''))

/** P1：步骤输出摘要（完整 JSON 悬浮可见，详情见任务页）。 */
function taskOutputText(task: WorkflowRunTask): string {
  if (!task.output || !Object.keys(task.output).length) return '—'
  const text = JSON.stringify(task.output)
  return text.length > 80 ? `${text.slice(0, 80)}…` : text
}

function openRuns(row: Workflow): void {
  runsTarget.value = row
  runsOpen.value = true
}

function refreshList(): void {
  void workflowsQuery.refetch()
}

function refreshRuns(): void {
  void runsQuery.refetch()
}

async function cancelRun(runId: string): Promise<void> {
  try {
    await cancelRunMut.mutateAsync(runId)
    messageApi.success('已请求取消编排')
    await runsQuery.refetch()
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

async function retryRun(runId: string): Promise<void> {
  try {
    const result = await retryRunMut.mutateAsync(runId)
    messageApi.success(`已从步骤 ${result.retry_from_seq} 重试，新 Run：${result.run_id}`)
    await runsQuery.refetch()
  } catch (error) {
    messageApi.error(describeError(error))
  }
}
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="mx-auto w-full max-w-7xl px-4 py-6 md:px-8">
      <!-- 标题栏 -->
      <div class="mb-5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 class="text-base font-semibold text-slate-800">编排（Workflows）</h2>
          <p class="mt-1 text-xs text-slate-500">
            顺序步骤编排：condition 条件跳过、input_map 数据映射，运行历史可追溯到具体任务
          </p>
        </div>
        <div class="flex items-center gap-2">
          <NButton quaternary :loading="workflowsQuery.isFetching.value" @click="refreshList">
            <template #icon><AppIcon name="refresh" :size="14" /></template>
            刷新
          </NButton>
          <NButton type="primary" @click="openCreate">
            <template #icon><AppIcon name="plus" :size="14" /></template>
            新建编排
          </NButton>
        </div>
      </div>

      <!-- 编排列表 -->
      <div class="overflow-hidden rounded-xl border border-slate-200 bg-white">
        <NDataTable
          :columns="columns"
          :data="rows"
          :loading="workflowsQuery.isFetching.value && !rows.length"
          :row-key="(row) => row.id"
          :pagination="false"
          :scroll-x="900"
          size="small"
        />
      </div>
      <p v-if="workflowsQuery.error.value" class="mt-3 text-xs text-rose-600">
        {{ describeError(workflowsQuery.error.value) }}
      </p>
      <p v-else-if="!rows.length && !workflowsQuery.isFetching.value" class="mt-3 text-xs text-slate-500">
        还没有编排，点击「新建编排」把多个 Agent 串成一条流水线。
      </p>

      <!-- 新建 / 编辑抽屉 -->
      <NDrawer v-model:show="editOpen" :width="780" placement="right">
        <NDrawerContent :title="editingId ? '编辑编排' : '新建编排'" closable>
          <div class="space-y-4">
            <section class="rounded-xl border border-slate-200 bg-white p-4">
              <h3 class="text-[13px] font-semibold text-slate-900">基本信息</h3>
              <NForm class="mt-3" label-placement="top">
                <div class="grid gap-3 sm:grid-cols-2">
                  <NFormItem label="名称">
                    <NInput v-model:value="form.name" placeholder="研究并摘要流水线" />
                  </NFormItem>
                  <NFormItem label="Key（留空自动生成 wf_xxxxxxxx）">
                    <NInput
                      v-model:value="form.key"
                      :disabled="Boolean(editingId)"
                      placeholder="留空则由后端生成"
                    />
                  </NFormItem>
                  <NFormItem label="失败策略">
                    <NSelect v-model:value="form.on_failure" :options="onFailureOptions" />
                  </NFormItem>
                  <NFormItem label="总超时（秒）">
                    <NInputNumber v-model:value="form.timeout_s" :min="1" :max="7200" :step="30" class="w-full" />
                  </NFormItem>
                  <NFormItem label="说明" class="sm:col-span-2">
                    <NInput
                      v-model:value="form.description"
                      type="textarea"
                      :autosize="{ minRows: 2, maxRows: 4 }"
                      placeholder="可选，简述该编排的用途"
                    />
                  </NFormItem>
                  <div class="flex items-center justify-between rounded-lg bg-slate-50 px-3 py-2 sm:col-span-2">
                    <span class="text-xs text-slate-500">启用（停用后不可运行）</span>
                    <NSwitch v-model:value="form.enabled" size="small" />
                  </div>
                </div>
              </NForm>
            </section>

            <section class="rounded-xl border border-slate-200 bg-white p-4">
              <div class="flex items-center justify-between">
                <h3 class="text-[13px] font-semibold text-slate-900">步骤（按顺序执行）</h3>
                <NButton size="tiny" secondary @click="addStep">添加步骤</NButton>
              </div>
              <p v-if="loadingDetail" class="mt-3 text-xs text-slate-400">步骤加载中…</p>
              <p v-else-if="!form.steps.length" class="mt-3 text-xs text-slate-400">
                还没有步骤，至少需要 1 步。
              </p>
              <div class="mt-3 space-y-3">
                <div
                  v-for="(step, index) in form.steps"
                  :key="index"
                  class="rounded-lg border border-slate-200 bg-slate-50/60 p-3"
                >
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="rounded bg-slate-200/70 px-2 py-0.5 font-mono text-[11px] text-slate-600">
                      #{{ index + 1 }}
                    </span>
                    <NSelect
                      :value="step.step_type"
                      :options="stepTypeOptions"
                      size="small"
                      class="w-[132px] shrink-0"
                      @update:value="(value: unknown) => onStepTypeChange(step, value)"
                    />
                    <NSelect
                      v-if="step.step_type === 'agent'"
                      :value="step.agent_id"
                      :options="agentOptions"
                      placeholder="选择 Agent"
                      size="small"
                      filterable
                      class="min-w-[180px] flex-1"
                      @update:value="(value: unknown) => onAgentChange(step, value)"
                    />
                    <span v-else class="flex-1 text-xs text-slate-500">
                      Python 步骤：直接执行代码，可读取 input / steps / prev
                    </span>
                    <NButton size="tiny" quaternary :disabled="index === 0" @click="moveStep(index, -1)">
                      上移
                    </NButton>
                    <NButton
                      size="tiny"
                      quaternary
                      :disabled="index === form.steps.length - 1"
                      @click="moveStep(index, 1)"
                    >
                      下移
                    </NButton>
                    <NButton size="tiny" quaternary type="error" @click="removeStep(index)">删除</NButton>
                  </div>

                  <label v-if="step.step_type === 'agent'" class="mt-3 block text-xs text-slate-500">
                    配置实例（可选，仅列出该 Agent 的配置；切换 Agent 会清空）
                    <NSelect
                      :value="step.config_id"
                      :options="configOptionsFor(step.agent_id)"
                      placeholder="默认配置"
                      size="small"
                      clearable
                      class="mt-1"
                      @update:value="(value: unknown) => onConfigChange(step, value)"
                    />
                  </label>

                  <div v-if="step.step_type === 'python'" class="mt-3">
                    <span class="text-xs text-slate-500">
                      Python 代码（给 result 赋值，输出需为 dict）
                    </span>
                    <NInput
                      v-model:value="step.code"
                      type="textarea"
                      size="small"
                      class="mt-1 font-mono"
                      :autosize="{ minRows: 6, maxRows: 18 }"
                      placeholder='例：result = {"query": input.get("query"), "count": len(steps)}'
                    />
                    <p class="mt-1 text-[11px] text-slate-400">
                      可用变量：<code class="font-mono">input</code>（编排输入）、
                      <code class="font-mono">steps</code>（{seq: 输出}）、
                      <code class="font-mono">prev</code>（上一步输出）。
                    </p>
                  </div>

                  <div v-if="step.step_type === 'agent'" class="mt-3">
                    <div class="flex items-center justify-between">
                      <span class="text-xs text-slate-500">入参映射 input_map</span>
                      <NButton size="tiny" quaternary @click="addRow(step.input_map)">添加映射</NButton>
                    </div>
                    <div
                      v-for="(row, rowIndex) in step.input_map"
                      :key="rowIndex"
                      class="mt-2 flex items-center gap-2"
                    >
                      <NInput
                        v-model:value="row.key"
                        size="small"
                        placeholder="目标字段，如 query"
                        class="w-[150px] shrink-0"
                      />
                      <NInput
                        v-model:value="row.value"
                        size="small"
                        placeholder="$.input.x / $.steps.0.output.y / $.prev.output.z / 字面量"
                        class="min-w-0 flex-1 font-mono"
                      />
                      <NButton size="tiny" quaternary type="error" @click="removeRow(step.input_map, rowIndex)">
                        删除
                      </NButton>
                    </div>
                    <p v-if="!step.input_map.length" class="mt-1 text-[11px] text-slate-400">
                      全部留空则继承上一步输出。
                    </p>
                  </div>

                  <div class="mt-3">
                    <div class="flex items-center justify-between">
                      <span class="text-xs text-slate-500">执行条件 condition（全部相等才执行）</span>
                      <NButton size="tiny" quaternary @click="addRow(step.condition)">添加条件</NButton>
                    </div>
                    <div
                      v-for="(row, rowIndex) in step.condition"
                      :key="rowIndex"
                      class="mt-2 flex items-center gap-2"
                    >
                      <NInput
                        v-model:value="row.key"
                        size="small"
                        placeholder="jsonpath，如 $.prev.output.status"
                        class="w-[240px] shrink-0 font-mono"
                      />
                      <NInput
                        v-model:value="row.value"
                        size="small"
                        placeholder='期望值：ok / true / 3（先按 JSON 解析）'
                        class="min-w-0 flex-1 font-mono"
                      />
                      <NButton size="tiny" quaternary type="error" @click="removeRow(step.condition, rowIndex)">
                        删除
                      </NButton>
                    </div>
                    <p v-if="!step.condition.length" class="mt-1 text-[11px] text-slate-400">
                      无条件则始终执行该步。
                    </p>
                  </div>

                  <div v-if="step.step_type === 'agent'" class="mt-3">
                    <span class="text-xs text-slate-500">步骤参数 params（JSON，覆盖配置实例同名参数）</span>
                    <NInput
                      v-model:value="step.params_text"
                      type="textarea"
                      size="small"
                      class="mt-1 font-mono"
                      :autosize="{ minRows: 2, maxRows: 6 }"
                      placeholder='{"default_role": "fast"}，留空则使用配置实例参数'
                    />
                  </div>

                  <div v-if="step.step_type === 'agent'" class="mt-3">
                    <span class="text-xs text-slate-500">模型覆盖 model_overrides（JSON，透传到运行记录）</span>
                    <NInput
                      v-model:value="step.model_overrides_text"
                      type="textarea"
                      size="small"
                      class="mt-1 font-mono"
                      :autosize="{ minRows: 2, maxRows: 6 }"
                      placeholder='{"chat": "cloud-model"}，留空不覆盖'
                    />
                  </div>
                </div>
              </div>
            </section>
          </div>

          <div class="mt-6 flex items-center justify-between gap-3">
            <span v-if="formError" class="text-xs text-rose-600">{{ formError }}</span>
            <span v-else class="text-xs text-slate-400">保存会全量替换步骤列表。</span>
            <div class="flex gap-2">
              <NButton @click="editOpen = false">取消</NButton>
              <NButton
                type="primary"
                :loading="createMutation.isPending.value || updateMutation.isPending.value"
                @click="handleSave"
              >
                保存
              </NButton>
            </div>
          </div>
        </NDrawerContent>
      </NDrawer>

      <!-- 运行弹窗 -->
      <NModal
        v-model:show="runOpen"
        preset="card"
        :title="`运行编排：${runTarget?.name ?? ''}`"
        style="max-width: 520px"
      >
        <div class="space-y-2">
          <label class="block text-xs text-slate-500">
            整体输入 input（JSON）
            <NInput
              v-model:value="runInput"
              type="textarea"
              :rows="6"
              placeholder='{"query": "AI Agent 可观测性"}'
              class="mt-1 font-mono"
            />
          </label>
          <p class="text-[11px] text-slate-400">
            第一步用 <code class="font-mono">$.input.字段名</code> 引用这里的字段。
          </p>
          <p v-if="runError" class="text-[11.5px] text-rose-600">{{ runError }}</p>
        </div>
        <template #footer>
          <div class="flex justify-end gap-2">
            <NButton @click="runOpen = false">取消</NButton>
            <NButton type="primary" :loading="runMutation.isPending.value" @click="handleRun">启动运行</NButton>
          </div>
        </template>
      </NModal>

      <!-- 运行历史抽屉 -->
      <NDrawer v-model:show="runsOpen" :width="700" placement="right">
        <NDrawerContent :title="`运行历史：${runsTarget?.name ?? ''}`" closable>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="text-xs text-slate-500">
              共 {{ runsTotal }} 次运行{{ runsQuery.isFetching.value ? '（刷新中…）' : '' }}
            </span>
            <div class="flex items-center gap-2">
              <NSelect
                v-model:value="runStatusFilter"
                size="tiny"
                class="w-28"
                :options="[
                  { label: '全部状态', value: '' },
                  { label: '运行中', value: 'running' },
                  { label: '已完成', value: 'completed' },
                  { label: '失败', value: 'failed' },
                  { label: '已取消', value: 'cancelled' },
                ]"
              />
              <NButton size="tiny" quaternary @click="refreshRuns">刷新</NButton>
            </div>
          </div>

          <p v-if="runsError" class="mt-3 text-xs text-rose-600">{{ runsError }}</p>
          <p v-else-if="!runs.length && !runsQuery.isFetching.value" class="mt-3 text-xs text-slate-400">
            尚无运行记录，可在列表点击「运行」启动一次编排。
          </p>

          <div v-for="run in runs" :key="run.run_id" class="mt-3 rounded-xl border border-slate-200 bg-white p-4">
            <div class="flex flex-wrap items-center gap-2">
              <NTag size="small" :type="runTagType(run.status)" :bordered="false">
                {{ statusLabel(run.status) }}
              </NTag>
              <span class="font-mono text-[11px] text-slate-500" :title="run.run_id">
                {{ shortId(run.run_id, 10) }}
              </span>
              <span class="ml-auto text-[11px] text-slate-400">
                {{ formatEpoch(run.started_at) }} · {{ runDuration(run.started_at, run.finished_at) }}
              </span>
              <NButton
                v-if="run.status === 'running'"
                size="tiny"
                secondary
                type="error"
                :loading="cancelRunMut.isPending.value"
                @click="cancelRun(run.run_id)"
              >取消</NButton>
              <NButton
                v-else
                size="tiny"
                secondary
                :loading="retryRunMut.isPending.value"
                @click="retryRun(run.run_id)"
              >从失败步重试</NButton>
            </div>
            <p v-if="run.error" class="mt-2 break-all font-mono text-[11px] text-rose-600">{{ run.error }}</p>
            <table class="mt-3 w-full border-collapse text-[12px]">
              <thead>
                <tr class="text-left text-[10.5px] uppercase tracking-wide text-slate-400">
                  <th class="py-1.5 pr-2 font-medium">序号</th>
                  <th class="py-1.5 pr-2 font-medium">Agent</th>
                  <th class="py-1.5 pr-2 font-medium">状态</th>
                  <th class="py-1.5 font-medium">任务</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-slate-100">
                <tr v-for="step in run.steps" :key="step.seq">
                  <td class="py-1.5 pr-2 font-mono text-slate-500">{{ step.seq }}</td>
                  <td class="py-1.5 pr-2 text-slate-700">
                    {{ step.step_type === 'python' ? 'Python 代码' : step.agent_id }}
                  </td>
                  <td class="py-1.5 pr-2">
                    <NTag size="small" :type="stepTagType(step.status)" :bordered="false">
                      {{ stepLabel(step.status) }}
                    </NTag>
                  </td>
                  <td class="py-1.5">
                    <RouterLink
                      v-if="step.task_id"
                      :to="`/tasks/${step.task_id}`"
                      class="font-mono text-[11px] text-indigo-600 hover:text-indigo-800"
                      :title="step.task_id"
                    >
                      {{ shortId(step.task_id, 10) }}
                    </RouterLink>
                    <span v-else class="text-slate-400">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <section v-if="runTasks.length" class="mt-4 rounded-xl border border-slate-200 bg-white p-4">
            <h3 class="text-[13px] font-semibold text-slate-900">关联任务</h3>
            <table class="mt-2 w-full border-collapse text-[12px]">
              <thead>
                <tr class="text-left text-[10.5px] uppercase tracking-wide text-slate-400">
                  <th class="py-1.5 pr-2 font-medium">任务</th>
                  <th class="py-1.5 pr-2 font-medium">步骤</th>
                  <th class="py-1.5 pr-2 font-medium">Agent</th>
                  <th class="py-1.5 pr-2 font-medium">状态</th>
                  <th class="py-1.5 pr-2 font-medium">输出</th>
                  <th class="py-1.5 font-medium">创建时间</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-slate-100">
                <tr v-for="task in runTasks" :key="task.task_id">
                  <td class="py-1.5 pr-2">
                    <RouterLink
                      :to="`/tasks/${task.task_id}`"
                      class="font-mono text-[11px] text-indigo-600 hover:text-indigo-800"
                      :title="task.task_id"
                    >
                      {{ shortId(task.task_id, 10) }}
                    </RouterLink>
                  </td>
                  <td class="py-1.5 pr-2 font-mono text-slate-500">{{ task.step_seq ?? '—' }}</td>
                  <td class="py-1.5 pr-2 text-slate-700">{{ task.agent_id }}</td>
                  <td class="py-1.5 pr-2">
                    <NTag size="small" :type="runTagType(task.status)" :bordered="false">
                      {{ statusLabel(task.status) }}
                    </NTag>
                  </td>
                  <td class="max-w-[16rem] truncate py-1.5 pr-2 font-mono text-[11px] text-slate-500" :title="taskOutputText(task)">
                    {{ taskOutputText(task) }}
                  </td>
                  <td class="py-1.5 text-xs text-slate-500">{{ formatDateTime(task.created_at) }}</td>
                </tr>
              </tbody>
            </table>
          </section>

          <div v-if="runsTotal > runLimit" class="mt-3 flex items-center justify-end gap-2">
            <NButton size="tiny" secondary :disabled="runLimit <= 50" @click="runLimit = Math.max(50, runLimit - 50)">收起</NButton>
            <NButton size="tiny" secondary @click="runLimit += 50">加载更多（{{ runLimit }} / {{ runsTotal }}）</NButton>
          </div>
        </NDrawerContent>
      </NDrawer>
    </div>
  </div>
</template>
