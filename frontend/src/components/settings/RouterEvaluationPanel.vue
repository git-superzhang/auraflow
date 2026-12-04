<script setup lang="ts">
/**
 * 路由评测面板：评测集、评测运行、配置版本、灰度规则四分区。
 * 依赖: @/api/queries/routerEvaluation；对应 backend/app/api/routes/router_evaluation.py。
 */
import { computed, h, onMounted, ref, watch } from 'vue'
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
  NTabPane,
  NTabs,
  NTag,
  useMessage,
  type DataTableColumns,
} from 'naive-ui'

import { describeError } from '@/api/client'
import {
  useCreateEvalSetMutation,
  useCreateVersionMutation,
  useEvalRunsQuery,
  useEvalSamplesQuery,
  useEvalSetsQuery,
  useExecuteEvalMutation,
  useImportEvalSetMutation,
  useRolloutQuery,
  useSetRolloutMutation,
  useConfigVersionsQuery,
  useApplyVersionMutation,
  useRollbackVersionMutation,
  type EvalRun,
  type EvalSet,
  type ConfigVersion,
  type RolloutRule,
} from '@/api/queries/routerEvaluation'
import AppIcon from '@/components/AppIcon.vue'

const messageApi = useMessage()

type TabKey = 'sets' | 'runs' | 'versions' | 'rollout'
const tab = ref<TabKey>('sets')

// ============= 评测集 sets =============
const setsQuery = useEvalSetsQuery()
const sets = computed(() => setsQuery.data.value?.items ?? [])

const selectedSetId = ref<string | null>(null)
const selectedSet = computed(() => sets.value.find((s) => s.id === selectedSetId.value) ?? null)

const createSetMutation = useCreateEvalSetMutation()
const importSetMutation = useImportEvalSetMutation()

const createModalOpen = ref(false)
const createForm = ref({ name: '', task: 'general_chat' })

const importFormOpen = ref(false)
const importFile = ref<File | null>(null)
const importTask = ref('general_chat')
const importName = ref('')

function openCreateSet(): void {
  createForm.value = { name: '', task: 'general_chat' }
  createModalOpen.value = true
}

async function submitCreateSet(): Promise<void> {
  if (!createForm.value.name.trim()) {
    messageApi.error('请输入评测集名称')
    return
  }
  try {
    await createSetMutation.mutateAsync(createForm.value)
    messageApi.success('评测集已创建')
    createModalOpen.value = false
  } catch (e) {
    messageApi.error(describeError(e))
  }
}

function openImportSet(): void {
  importFormOpen.value = true
}

async function submitImportSet(): Promise<void> {
  if (!importFile.value) {
    messageApi.error('请选择文件')
    return
  }
  try {
    await importSetMutation.mutateAsync({
      file: importFile.value,
      opts: { task: importTask.value, name: importName.value || undefined },
    })
    messageApi.success('评测集已导入')
    importFormOpen.value = false
    importFile.value = null
    importName.value = ''
  } catch (e) {
    messageApi.error(describeError(e))
  }
}

// 选中评测集时加载样本
const samplesQuery = useEvalSamplesQuery(selectedSetId)
const samples = computed(() => samplesQuery.data.value?.items ?? [])

// 评测集列表列
const setColumns: DataTableColumns<EvalSet> = [
  { title: '名称', key: 'name', width: 220 },
  { title: 'Task', key: 'task', width: 160 },
  { title: '样本数', key: 'sample_count', width: 80, align: 'right' },
  { title: '来源', key: 'source', width: 100 },
  {
    title: '创建时间',
    key: 'created_at',
    width: 160,
    render: (row) => new Date(row.created_at).toLocaleString('zh-CN'),
  },
  {
    title: '操作',
    key: 'actions',
    width: 200,
    render: (row) => {
      selectedSetId.value = row.id
      return null // 选中逻辑在 onUpdate:checked-row-keys
    },
  },
]

const selectedRowKeys = ref<string[]>([])
function onUpdateSelected(keys: Array<string | number>): void {
  selectedRowKeys.value = keys.map(String)
  selectedSetId.value = typeof keys[0] === 'string' ? keys[0] : (keys[0] !== undefined ? String(keys[0]) : null)
}

// ============= 评测运行 runs =============
const runsQuery = useEvalRunsQuery()
const runs = computed(() => runsQuery.data.value?.items ?? [])

const runVersion = ref<number | null>(null)
const executeMutation = useExecuteEvalMutation()
const runResultOpen = ref(false)
const runResult = ref<EvalRun | null>(null)

async function executeRun(): Promise<void> {
  if (!selectedSetId.value) {
    messageApi.warning('请先选择评测集')
    return
  }
  try {
    const result = await executeMutation.mutateAsync({
      setId: selectedSetId.value,
      configVersion: runVersion.value ?? undefined,
    })
    runResult.value = result
    runResultOpen.value = true
    messageApi.success(`评测完成，准确率 ${result.metrics.accuracy?.toFixed(1) ?? '-'}%`)
  } catch (e) {
    messageApi.error(describeError(e))
  }
}

// 运行列表列
const runColumns: DataTableColumns<EvalRun> = [
  {
    title: '状态',
    key: 'status',
    width: 100,
    render: (row) => {
      const tones: Record<string, string> = {
        running: 'bg-slate-100 text-slate-600',
        completed: 'bg-emerald-50 text-emerald-700',
        failed: 'bg-rose-50 text-rose-700',
      }
      return h(
        'span',
        { class: `inline-flex rounded-full px-2 py-0.5 text-[10px] font-medium ${tones[row.status] ?? 'bg-slate-100 text-slate-600'}` },
        row.status,
      )
    },
  },
  {
    title: '准确率',
    key: 'metrics.accuracy',
    width: 100,
    render: (row) =>
      row.status === 'completed' && typeof row.metrics.accuracy === 'number'
        ? `${(row.metrics.accuracy * 100).toFixed(1)}%`
        : '-',
  },
  {
    title: '误路由率',
    key: 'metrics.misroute_rate',
    width: 100,
    render: (row) =>
      row.status === 'completed' && typeof row.metrics.misroute_rate === 'number'
        ? `${(row.metrics.misroute_rate * 100).toFixed(1)}%`
        : '-',
  },
  {
    title: 'P50/P95',
    key: 'latency',
    width: 140,
    render: (row) => {
      const m = row.metrics
      if (!m) return '-'
      return `${m.p50_ms ?? '-'}ms / ${m.p95_ms ?? '-'}ms`
    },
  },
  {
    title: '配置版本',
    key: 'metrics.config_version',
    width: 100,
    render: (row) => (row.metrics?.config_version ? `v${row.metrics.config_version}` : '当前'),
  },
  {
    title: '时间',
    key: 'created_at',
    width: 160,
    render: (row) => new Date(row.created_at).toLocaleString('zh-CN'),
  },
  {
    title: '操作',
    key: 'actions',
    width: 80,
    render: (row) =>
      row.status === 'completed' || row.status === 'failed'
        ? h(NButton, {
            size: 'small',
            quaternary: true,
            onClick: () => {
              runResult.value = row
              runResultOpen.value = true
            },
          }, { default: () => '详情' })
        : null,
  },
]

// ============= 配置版本 versions =============
const versionsQuery = useConfigVersionsQuery()
const versions = computed(() => versionsQuery.data.value?.items ?? [])
const createVersionMutation = useCreateVersionMutation()
const applyVersionMutation = useApplyVersionMutation()
const rollbackVersionMutation = useRollbackVersionMutation()

const versionsColumns: DataTableColumns<ConfigVersion> = [
  {
    title: '版本',
    key: 'version',
    width: 80,
    render: (row) => `v${row.version}`,
  },
  { title: '来源', key: 'source', width: 160 },
  { title: '操作者', key: 'operator', width: 120 },
  {
    title: '时间',
    key: 'created_at',
    width: 160,
    render: (row) => new Date(row.created_at).toLocaleString('zh-CN'),
  },
  {
    title: '操作',
    key: 'actions',
    width: 200,
    render: (row) =>
      h('div', { class: 'flex gap-1.5' }, [
        h(
          NButton,
          {
            size: 'small',
            quaternary: true,
            loading: applyVersionMutation.isPending.value,
            onClick: () => handleApply(row),
          },
          { default: () => '应用' },
        ),
        h(
          NPopconfirm,
          { onPositiveClick: () => handleRollback(row) },
          {
            trigger: () =>
              h(NButton, { size: 'small', quaternary: true, loading: rollbackVersionMutation.isPending.value }, { default: () => '回滚' }),
            default: () => `确认回滚到 v${row.version}？将自动停用灰度规则。`,
          },
        ),
      ]),
  },
]

async function handleApply(row: ConfigVersion): Promise<void> {
  try {
    await applyVersionMutation.mutateAsync({ ref: row.version })
    messageApi.success(`已应用 v${row.version}，当前运行时配置已更新`)
  } catch (e) {
    messageApi.error(describeError(e))
  }
}

async function handleRollback(row: ConfigVersion): Promise<void> {
  try {
    const result = await rollbackVersionMutation.mutateAsync({ ref: row.version })
    messageApi.success(`已回滚到 v${result.rolled_back_to}，停用灰度 ${result.rollout_rules_reset} 条`)
  } catch (e) {
    messageApi.error(describeError(e))
  }
}

async function snapshotVersion(): Promise<void> {
  try {
    const result = await createVersionMutation.mutateAsync({})
    messageApi.success(`已保存快照 v${result.version}`)
  } catch (e) {
    messageApi.error(describeError(e))
  }
}

// ============= 灰度规则 rollout =============
const rolloutTask = ref('general_chat')
const rolloutQuery = useRolloutQuery(rolloutTask)
const rollout = computed<RolloutRule | null>(() => {
  const d = rolloutQuery.data.value
  if (!d) return null
  if ('items' in d) {
    const arr = d.items as RolloutRule[]
    return arr.find((r) => r.task === rolloutTask.value) ?? null
  }
  return d as RolloutRule
})

const setRolloutMutation = useSetRolloutMutation()
const rolloutMode = ref<'stable' | 'shadow' | 'percentage'>('stable')
const rolloutCandidate = ref<number | null>(null)
const rolloutPercentage = ref(0)

// 当 rollout 查询返回时同步表单
watch(rollout, (val) => {
  if (!val) return
  rolloutMode.value = val.mode
  rolloutCandidate.value = val.candidate_version
  rolloutPercentage.value = val.percentage
}, { immediate: true })

// 复用 RouterConfigView 中已有的 task 列表
import { vectorApi, type TaskInfo } from '@/api/queries/vector'

const rolloutTasks = ref<TaskInfo[]>([])

onMounted(async () => {
  try {
    rolloutTasks.value = await vectorApi.listTasks()
  } catch {
    /* 静默 */
  }
})

const rolloutModeLabel: Record<string, string> = {
  stable: '稳定（所有流量走当前配置）',
  shadow: '影子（记录候选结果但不改变真实返回）',
  percentage: '百分比（稳定 hash 分桶，命中候选版本）',
}

async function saveRollout(): Promise<void> {
  try {
    await setRolloutMutation.mutateAsync({
      task: rolloutTask.value,
      mode: rolloutMode.value,
      candidate_version: rolloutMode.value === 'stable' ? null : rolloutCandidate.value,
      percentage: rolloutMode.value === 'percentage' ? rolloutPercentage.value : 0,
    })
    messageApi.success('灰度规则已保存')
  } catch (e) {
    messageApi.error(describeError(e))
  }
}
</script>

<template>
  <div class="space-y-4">
    <NTabs v-model:value="tab" animated>
      <!-- ========== 评测集 ========== -->
      <NTabPane name="sets" tab="评测集">
        <div class="space-y-3">
          <!-- 操作栏 -->
          <div class="flex flex-wrap items-center gap-2">
            <NButton size="small" type="primary" @click="openCreateSet">
              <template #icon><AppIcon name="plus" :size="14" /></template>
              新建评测集
            </NButton>
            <NButton size="small" @click="openImportSet">
              <template #icon><AppIcon name="upload" :size="14" /></template>
              导入 CSV / JSON
            </NButton>
            <NButton
              size="small"
              quaternary
              :loading="setsQuery.isFetching.value"
              @click="void setsQuery.refetch()"
            >
              <template #icon><AppIcon name="refresh" :size="14" /></template>
              刷新
            </NButton>
            <span v-if="selectedSet" class="ml-2 text-xs text-slate-500">
              已选：<span class="font-medium text-slate-700">{{ selectedSet.name }}</span>
              · {{ selectedSet.sample_count }} 样本 · task={{ selectedSet.task }}
            </span>
          </div>

          <!-- 列表 -->
          <NDataTable
            :columns="setColumns"
            :data="sets"
            :loading="setsQuery.isPending.value"
            :row-key="(row: EvalSet) => row.id"
            :checked-row-keys="selectedRowKeys"
            @update:checked-row-keys="onUpdateSelected"
            :single-line="false"
            :max-height="280"
            size="small"
          />

          <!-- 已选评测集的样本预览 -->
          <div v-if="selectedSet" class="rounded-xl border border-slate-200 bg-white">
            <div class="border-b border-slate-100 bg-slate-50/60 px-4 py-2">
              <span class="text-[11px] font-medium uppercase tracking-wide text-slate-500">
                样本预览（前 {{ Math.min(samples.length, 20) }} / {{ selectedSet.sample_count }}）
              </span>
            </div>
            <div v-if="samplesQuery.isPending.value" class="px-4 py-6 text-center text-xs text-slate-400">
              加载中…
            </div>
            <div v-else-if="!samples.length" class="px-4 py-6 text-center text-xs text-slate-400">
              该评测集没有样本
            </div>
            <div v-else class="divide-y divide-slate-50">
              <div
                v-for="sample in samples.slice(0, 20)"
                :key="sample.id"
                class="flex items-start gap-3 px-4 py-2 text-xs"
              >
                <code class="mt-0.5 w-24 shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
                  {{ sample.expected_label }}
                </code>
                <span class="min-w-0 flex-1 truncate text-slate-600" :title="sample.input">
                  {{ sample.input }}
                </span>
                <NTag v-if="sample.tags.length" size="small" round>{{ sample.tags.slice(0, 2).join(' · ') }}</NTag>
              </div>
            </div>
          </div>
        </div>
      </NTabPane>

      <!-- ========== 评测运行 ========== -->
      <NTabPane name="runs" tab="评测运行">
        <div class="space-y-3">
          <!-- 执行面板 -->
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="text-sm font-medium text-slate-800">执行评测</p>
            <p class="mt-0.5 text-xs text-slate-400">
              选择评测集（在「评测集」tab 中选中）→ 指定配置版本（可选，不填则用当前快照）→ 执行
            </p>
            <div class="mt-3 flex flex-wrap items-center gap-3">
              <div v-if="selectedSet" class="text-xs text-slate-600">
                评测集：<span class="font-medium text-slate-800">{{ selectedSet.name }}</span>
              </div>
              <div v-else class="text-xs text-slate-400">请先在「评测集」tab 选中一个评测集</div>
              <div class="flex items-center gap-2">
                <span class="text-xs text-slate-500">配置版本</span>
                <NInputNumber
                  v-model:value="runVersion"
                  size="small"
                  :min="1"
                  :placeholder="'当前'"
                  class="w-24"
                />
              </div>
              <NButton
                type="primary"
                size="small"
                :loading="executeMutation.isPending.value"
                :disabled="!selectedSet"
                @click="executeRun"
              >
                <template #icon><AppIcon name="sparkles" :size="14" /></template>
                开始评测
              </NButton>
            </div>
          </div>

          <!-- 运行历史 -->
          <div class="rounded-xl border border-slate-200 bg-white">
            <div class="border-b border-slate-100 bg-slate-50/60 px-4 py-2">
              <span class="text-[11px] font-medium uppercase tracking-wide text-slate-500">运行历史</span>
            </div>
            <NDataTable
              :columns="runColumns"
              :data="runs"
              :loading="runsQuery.isPending.value"
              :row-key="(row: EvalRun) => row.id"
              size="small"
              :max-height="300"
            />
          </div>
        </div>
      </NTabPane>

      <!-- ========== 配置版本 ========== -->
      <NTabPane name="versions" tab="配置版本">
        <div class="space-y-3">
          <div class="flex flex-wrap items-center gap-2">
            <NButton
              size="small"
              type="primary"
              :loading="createVersionMutation.isPending.value"
              @click="snapshotVersion"
            >
              <template #icon><AppIcon name="plus" :size="14" /></template>
              保存当前快照
            </NButton>
            <NButton
              size="small"
              quaternary
              :loading="versionsQuery.isFetching.value"
              @click="void versionsQuery.refetch()"
            >
              <template #icon><AppIcon name="refresh" :size="14" /></template>
              刷新
            </NButton>
          </div>
          <p class="text-[11px] text-slate-400">
            每次调用「应用」或「回滚」会自动创建新版本，source 字段标记操作类型。
          </p>
          <NDataTable
            :columns="versionsColumns"
            :data="versions"
            :loading="versionsQuery.isPending.value"
            :row-key="(row: ConfigVersion) => row.id"
            size="small"
            :max-height="300"
          />
        </div>
      </NTabPane>

      <!-- ========== 灰度规则 ========== -->
      <NTabPane name="rollout" tab="灰度规则">
        <div class="space-y-3">
          <div class="rounded-xl border border-slate-200 bg-white p-4">
            <p class="text-sm font-medium text-slate-800">配置灰度</p>
            <p class="mt-0.5 text-xs text-slate-400">
              shadow 模式只记录候选结果不改变真实返回；percentage 模式稳定 hash 分桶命中候选版本。回滚自动停用所有灰度规则。
            </p>

            <div class="mt-4 space-y-4">
              <div class="flex items-center gap-3">
                <span class="w-24 shrink-0 text-xs text-slate-500">Task</span>
                <NSelect
                  v-model:value="rolloutTask"
                  :options="rolloutTasks.map((t) => ({ label: t.task, value: t.task }))"
                  size="small"
                  filterable
                  class="w-48"
                />
                <NButton size="small" quaternary @click="void rolloutQuery.refetch()">
                  <template #icon><AppIcon name="refresh" :size="14" /></template>
                  查询
                </NButton>
              </div>

              <div class="flex items-center gap-3">
                <span class="w-24 shrink-0 text-xs text-slate-500">模式</span>
                <NSelect
                  v-model:value="rolloutMode"
                  :options="[
                    { label: rolloutModeLabel.stable, value: 'stable' },
                    { label: rolloutModeLabel.shadow, value: 'shadow' },
                    { label: rolloutModeLabel.percentage, value: 'percentage' },
                  ]"
                  size="small"
                  class="w-72"
                />
              </div>

              <div v-if="rolloutMode !== 'stable'" class="flex items-center gap-3">
                <span class="w-24 shrink-0 text-xs text-slate-500">候选版本</span>
                <NInputNumber
                  v-model:value="rolloutCandidate"
                  size="small"
                  :min="1"
                  class="w-32"
                />
                <span class="text-[11px] text-slate-400">
                  需在「配置版本」tab 中已存在的版本号
                </span>
              </div>

              <div v-if="rolloutMode === 'percentage'" class="flex items-center gap-3">
                <span class="w-24 shrink-0 text-xs text-slate-500">灰度比例</span>
                <NInputNumber
                  v-model:value="rolloutPercentage"
                  size="small"
                  :min="0"
                  :max="100"
                  class="w-32"
                />
                <span class="text-[11px] text-slate-400">%</span>
              </div>

              <div class="pt-2">
                <NButton
                  type="primary"
                  size="small"
                  :loading="setRolloutMutation.isPending.value"
                  @click="saveRollout"
                >
                  保存灰度规则
                </NButton>
              </div>
            </div>
          </div>
        </div>
      </NTabPane>
    </NTabs>

    <!-- ========== 新建评测集 Modal ========== -->
    <NModal
      v-model:show="createModalOpen"
      preset="card"
      :title="'新建评测集'"
      :style="{ width: '480px' }"
    >
      <NForm>
        <NFormItem label="名称">
          <NInput v-model:value="createForm.name" placeholder="如 chat-intent-v1" />
        </NFormItem>
        <NFormItem label="Task">
          <NInput v-model:value="createForm.task" placeholder="general_chat" />
        </NFormItem>
      </NForm>
      <template #footer>
        <div class="flex justify-end gap-2">
          <NButton quaternary @click="createModalOpen = false">取消</NButton>
          <NButton type="primary" :loading="createSetMutation.isPending.value" @click="submitCreateSet">
            创建
          </NButton>
        </div>
      </template>
    </NModal>

    <!-- ========== 导入评测集 Modal ========== -->
    <NModal
      v-model:show="importFormOpen"
      preset="card"
      :title="'导入评测集'"
      :style="{ width: '520px' }"
    >
      <div class="space-y-3">
        <p class="text-xs text-slate-500">
          支持 CSV 或 JSON 文件。CSV 需包含 <code>input</code>/<code>expected_label</code> 列；JSON 需为数组或含 <code>samples</code> 数组。
        </p>
        <div>
          <label class="text-xs font-medium text-slate-600">选择文件</label>
          <input
            type="file"
            accept=".csv,.json"
            class="mt-1 block w-full text-xs"
            @change="(e: Event) => { importFile = (e.target as HTMLInputElement).files?.[0] ?? null }"
          />
        </div>
        <NFormItem label="Task">
          <NInput v-model:value="importTask" placeholder="general_chat" />
        </NFormItem>
        <NFormItem label="名称（可选）">
          <NInput v-model:value="importName" placeholder="默认用文件名" />
        </NFormItem>
      </div>
      <template #footer>
        <div class="flex justify-end gap-2">
          <NButton quaternary @click="importFormOpen = false">取消</NButton>
          <NButton type="primary" :loading="importSetMutation.isPending.value" @click="submitImportSet">
            导入
          </NButton>
        </div>
      </template>
    </NModal>

    <!-- ========== 评测运行结果 Drawer ========== -->
    <NDrawer v-model:show="runResultOpen" :width="720" placement="right">
      <NDrawerContent title="评测结果" closable>
        <div v-if="runResult" class="space-y-4">
          <!-- 指标摘要 -->
          <div class="grid grid-cols-3 gap-2 rounded-xl border border-slate-200 bg-white p-3">
            <div>
              <p class="text-[10px] uppercase tracking-wide text-slate-500">准确率</p>
              <p class="text-lg font-semibold text-emerald-600">
                {{ runResult.metrics.accuracy !== undefined ? `${(runResult.metrics.accuracy * 100).toFixed(1)}%` : '-' }}
              </p>
            </div>
            <div>
              <p class="text-[10px] uppercase tracking-wide text-slate-500">误路由率</p>
              <p class="text-lg font-semibold text-rose-600">
                {{ runResult.metrics.misroute_rate !== undefined ? `${(runResult.metrics.misroute_rate * 100).toFixed(1)}%` : '-' }}
              </p>
            </div>
            <div>
              <p class="text-[10px] uppercase tracking-wide text-slate-500">样本数</p>
              <p class="text-lg font-semibold text-slate-900">{{ runResult.metrics.sample_count }}</p>
            </div>
          </div>

          <!-- 详细指标 -->
          <div class="rounded-xl border border-slate-200 bg-white p-3">
            <p class="text-[11px] font-medium text-slate-500">延迟</p>
            <div class="mt-2 grid grid-cols-3 gap-2 text-xs">
              <div>P50: <span class="font-mono">{{ runResult.metrics.p50_ms ?? '- ' }}ms</span></div>
              <div>P95: <span class="font-mono">{{ runResult.metrics.p95_ms ?? '- ' }}ms</span></div>
              <div>F1 macro: <span class="font-mono">{{ runResult.metrics.macro_f1?.toFixed(3) ?? '-' }}</span></div>
            </div>
          </div>

          <!-- 逐样本结果 -->
          <div>
            <p class="mb-2 text-[11px] font-medium text-slate-500">逐样本结果</p>
            <div class="max-h-96 space-y-2 overflow-auto">
              <div
                v-for="(item, idx) in runResult.results"
                :key="item.sample_id"
                class="rounded-lg border p-2.5 text-xs"
                :class="item.expected === item.actual ? 'border-emerald-200 bg-emerald-50/50' : 'border-rose-200 bg-rose-50/50'"
              >
                <div class="flex items-start gap-2">
                  <span class="font-mono text-[10px] text-slate-400">#{{ idx + 1 }}</span>
                  <span class="flex-1 min-w-0" :title="item.input">{{ item.input }}</span>
                </div>
                <div class="mt-1.5 flex items-center gap-2">
                  <code class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
                    期望: {{ item.expected }}
                  </code>
                  <code
                    class="rounded px-1.5 py-0.5 text-[10px]"
                    :class="item.expected === item.actual ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'"
                  >
                    实际: {{ item.actual }}
                  </code>
                  <span class="text-[10px] text-slate-400">confidence: {{ item.confidence?.toFixed(3) ?? '-' }}</span>
                </div>
              </div>
              <div v-if="!runResult.results.length" class="py-4 text-center text-xs text-slate-400">无逐样本结果</div>
            </div>
          </div>
        </div>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>
