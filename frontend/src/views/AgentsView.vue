<script setup lang="ts">
/**
 * Agent 页面（重设计：左右分栏单页展开模式）。
 *
 * 左侧：Agent 列表（紧凑行 + 分类过滤 + 搜索）。
 * 右侧：单页详情面板，垂直堆叠 metadata / Schema / 配置实例 / 运行记录。
 * Agent 由代码包注册，前端不提供「新建 Agent」入口。
 */
import { computed, ref, watch } from 'vue'
import { NButton, NInput, useMessage } from 'naive-ui'
import { useRouter } from 'vue-router'

import { describeError } from '@/api/client'
import { useAgentQuery, useAgentsQuery } from '@/api/queries/agents'
import AgentConfigPanel from '@/components/agent/AgentConfigPanel.vue'
import AgentRunsPanel from '@/components/agent/AgentRunsPanel.vue'
import AppIcon from '@/components/AppIcon.vue'
import TaskCreateModal from '@/components/task/TaskCreateModal.vue'

const messageApi = useMessage()
const router = useRouter()
const agentsQuery = useAgentsQuery()
const selected = ref<string | null>(null)
const detailQuery = useAgentQuery(selected)
const search = ref('')
const runVisible = ref(false)

function handleCreated(taskId: string): void {
  void router.push({ name: 'task-detail', params: { taskId } })
}

const agents = computed(() => agentsQuery.data.value?.items ?? [])
const listError = computed(() =>
  agentsQuery.error.value ? describeError(agentsQuery.error.value) : '',
)
const detailError = computed(() =>
  detailQuery.error.value ? describeError(detailQuery.error.value) : '',
)

/** 分类过滤：全部 / chat / batch / system / adapter */
const categoryFilter = ref<string>('all')
const categories = computed(() => {
  const set = new Set<string>()
  agents.value.forEach((a) => set.add(a.category ?? 'unknown'))
  return ['all', ...Array.from(set).sort()]
})

/** 搜索 + 分类过滤后的 Agent 列表 */
const filteredAgents = computed(() => {
  const q = search.value.trim().toLowerCase()
  return agents.value.filter((a) => {
    if (categoryFilter.value !== 'all' && a.category !== categoryFilter.value) return false
    if (!q) return true
    return (
      a.name.toLowerCase().includes(q) ||
      a.description.toLowerCase().includes(q)
    )
  })
})

// 默认选中第一个 Agent
watch(
  agents,
  (list) => {
    if (!selected.value && list.length) selected.value = list[0].name
  },
  { immediate: true },
)

// 当前选中不在过滤结果中时自动切换
watch(filteredAgents, (list) => {
  if (!list.length) return
  if (selected.value && !list.some((a) => a.name === selected.value)) {
    selected.value = list[0].name
  }
})

function categoryBadge(category: string): string {
  switch (category) {
    case 'chat':
      return 'border-indigo-200 bg-indigo-50 text-indigo-700'
    case 'batch':
      return 'border-sky-200 bg-sky-50 text-sky-700'
    case 'system':
      return 'border-amber-200 bg-amber-50 text-amber-700'
    case 'adapter':
      return 'border-violet-200 bg-violet-50 text-violet-700'
    default:
      return 'border-slate-200 bg-slate-100 text-slate-600'
  }
}

function modeLabel(mode: string): string {
  switch (mode) {
    case 'sync':
      return '同步'
    case 'async':
      return '异步'
    default:
      return '同步+异步'
  }
}

function resourceClassLabel(cls: string): string {
  switch (cls) {
    case 'model':
      return '模型槽'
    case 'io':
      return 'IO 槽'
    case 'cpu':
      return 'CPU 槽'
    default:
      return cls
  }
}

function resourceLevelLabel(level: string): string {
  switch (level) {
    case 'high':
      return '高'
    case 'medium':
      return '中'
    default:
      return '低'
  }
}

async function copyToClipboard(text: string, label = '已复制'): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    messageApi.success(label)
  } catch {
    messageApi.error('复制失败')
  }
}

const detail = computed(() => detailQuery.data.value)

const inputSchemaText = computed(() =>
  detail.value ? JSON.stringify(detail.value.input_schema, null, 2) : '',
)
const outputSchemaText = computed(() =>
  detail.value ? JSON.stringify(detail.value.output_schema, null, 2) : '',
)
const configSchemaText = computed(() => {
  const schema = detail.value?.config_schema ?? {}
  return Object.keys(schema).length ? JSON.stringify(schema, null, 2) : ''
})
const configDefaultsText = computed(() => {
  const defs = detail.value?.config_defaults ?? {}
  return Object.keys(defs).length ? JSON.stringify(defs, null, 2) : ''
})
</script>

<template>
  <div class="flex h-full overflow-hidden">
    <!-- 左侧 Agent 列表 -->
    <aside class="flex w-72 shrink-0 flex-col border-r border-slate-200 bg-white">
      <div class="border-b border-slate-100 px-4 py-3">
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-semibold text-slate-900">Agent</h2>
          <span class="text-xs text-slate-400">{{ filteredAgents.length }} / {{ agents.length }}</span>
        </div>
        <p class="mt-0.5 text-[11px] text-slate-400">代码包扩展 · 重启注册</p>

        <NInput
          v-model:value="search"
          size="small"
          placeholder="搜索 Agent 名称或描述"
          clearable
          class="mt-3"
        >
          <template #prefix>
            <AppIcon name="search" :size="14" class="text-slate-400" />
          </template>
        </NInput>

        <div class="mt-2 flex flex-wrap gap-1">
          <button
            v-for="cat in categories"
            :key="cat"
            type="button"
            class="rounded-full border px-2 py-0.5 text-[10px] font-medium transition"
            :class="
              categoryFilter === cat
                ? 'border-indigo-300 bg-indigo-50 text-indigo-700'
                : 'border-slate-200 bg-white text-slate-500 hover:border-slate-300 hover:text-slate-700'
            "
            @click="categoryFilter = cat"
          >
            {{ cat === 'all' ? '全部' : cat }}
          </button>
        </div>
      </div>

      <div class="min-h-0 flex-1 overflow-y-auto">
        <div
          v-if="listError"
          class="m-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
        >
          {{ listError }}
          <button class="ml-2 font-medium underline" @click="agentsQuery.refetch()">重试</button>
        </div>

        <div v-else-if="agentsQuery.isPending.value && !filteredAgents.length" class="space-y-2 p-3">
          <div v-for="i in 5" :key="i" class="h-14 animate-pulse rounded-lg border border-slate-200 bg-slate-50" />
        </div>

        <div v-else-if="!filteredAgents.length" class="p-6 text-center text-xs text-slate-400">
          无匹配的 Agent
        </div>

        <button
          v-for="agent in filteredAgents"
          :key="agent.name"
          type="button"
          class="flex w-full items-start gap-3 border-l-2 px-4 py-3 text-left transition"
          :class="
            selected === agent.name
              ? 'border-indigo-500 bg-indigo-50/60'
              : 'border-transparent hover:bg-slate-50'
          "
          @click="selected = agent.name"
        >
          <div
            class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-xs font-semibold"
            :class="selected === agent.name ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-500'"
          >
            {{ agent.name.slice(0, 2).toUpperCase() }}
          </div>
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1.5">
              <span class="truncate text-[13px] font-medium text-slate-800">{{ agent.name }}</span>
              <span class="shrink-0 rounded px-1 py-0.5 text-[9px] font-medium" :class="categoryBadge(agent.category)">
                {{ agent.category }}
              </span>
            </div>
            <p class="mt-0.5 truncate text-[11px] text-slate-500">{{ agent.description || '—' }}</p>
            <div class="mt-1 flex items-center gap-x-2 gap-y-0.5 text-[10px] text-slate-400">
              <span>v{{ agent.version }}</span>
              <span class="h-1 w-1 rounded-full bg-slate-300" />
              <span>{{ modeLabel(agent.execution_mode) }}</span>
              <span v-if="agent.supports_batch" class="rounded bg-amber-100 px-1 py-0.5 font-medium text-amber-700">批</span>
            </div>
          </div>
        </button>
      </div>

      <div class="border-t border-slate-100 px-4 py-2">
        <NButton
          size="tiny"
          quaternary
          :loading="agentsQuery.isFetching.value"
          @click="agentsQuery.refetch()"
        >
          <template #icon><AppIcon name="refresh" :size="12" /></template>
          刷新列表
        </NButton>
      </div>
    </aside>

    <!-- 右侧详情面板 -->
    <main class="min-w-0 flex-1 overflow-y-auto bg-slate-50/50">
      <div v-if="!selected" class="flex h-full items-center justify-center text-sm text-slate-400">
        请选择一个 Agent 查看详情
      </div>

      <div v-else-if="detailQuery.isPending.value && !detail" class="space-y-4 p-6">
        <div class="h-28 animate-pulse rounded-xl border border-slate-200 bg-white" />
        <div class="h-48 animate-pulse rounded-xl border border-slate-200 bg-white" />
        <div class="h-32 animate-pulse rounded-xl border border-slate-200 bg-white" />
      </div>

      <div v-else-if="detailError" class="p-6">
        <div class="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {{ detailError }}
        </div>
      </div>

      <div v-else-if="detail" class="mx-auto max-w-4xl space-y-5 p-6">
        <!-- 头部卡片 -->
        <section class="panel p-5">
          <div class="flex flex-wrap items-start gap-4">
            <div class="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 to-purple-500 text-lg font-semibold text-white shadow-sm">
              {{ detail.name.slice(0, 2).toUpperCase() }}
            </div>
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <h1 class="text-lg font-semibold text-slate-900">{{ detail.name }}</h1>
                <span class="chip border border-emerald-200 bg-emerald-50 text-emerald-700">
                  <span class="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                  {{ detail.status }}
                </span>
                <span class="chip border" :class="categoryBadge(detail.category)">{{ detail.category }}</span>
                <span class="chip bg-slate-100 text-slate-600">v{{ detail.version }}</span>
              </div>
              <p class="mt-1 text-sm text-slate-500">{{ detail.description || '—' }}</p>
              <div class="mt-2 flex flex-wrap gap-1.5 text-[11px]">
                <span class="chip bg-slate-100 text-slate-600">{{ modeLabel(detail.execution_mode) }}</span>
                <span class="chip bg-slate-100 text-slate-600">默认: {{ detail.default_model_profile }}</span>
                <span class="chip" :class="detail.allow_cloud ? 'bg-sky-50 text-sky-700' : 'bg-slate-100 text-slate-500'">
                  {{ detail.allow_cloud ? '云端降级' : '仅本地' }}
                </span>
                <span v-if="detail.supports_batch" class="chip bg-amber-50 text-amber-700">支持批处理</span>
              </div>
            </div>
            <NButton
              size="small"
              type="primary"
              @click="runVisible = true"
            >
              <template #icon><AppIcon name="send" :size="14" /></template>
              立即运行
            </NButton>
            <NButton
              size="small"
              quaternary
              :loading="detailQuery.isFetching.value"
              @click="detailQuery.refetch()"
            >
              <template #icon><AppIcon name="refresh" :size="14" /></template>
              刷新
            </NButton>
          </div>
        </section>

        <!-- 元数据网格 -->
        <section class="panel p-5">
          <h3 class="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">元数据</h3>
          <dl class="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-4">
            <div class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <dt class="text-[10px] text-slate-400">Provider</dt>
              <dd class="mt-0.5 font-mono text-xs font-medium text-slate-700">{{ detail.provider }}</dd>
            </div>
            <div class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <dt class="text-[10px] text-slate-400">资源槽位</dt>
              <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ resourceClassLabel(detail.resource_class) }}</dd>
            </div>
            <div class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <dt class="text-[10px] text-slate-400">资源等级</dt>
              <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ resourceLevelLabel(detail.resource_level) }}</dd>
            </div>
            <div class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <dt class="text-[10px] text-slate-400">预计耗时</dt>
              <dd class="mt-0.5 text-xs font-medium text-slate-700">
                {{ detail.estimated_duration_ms >= 1000
                  ? `${(detail.estimated_duration_ms / 1000).toFixed(1)}s`
                  : `${detail.estimated_duration_ms}ms` }}
              </dd>
            </div>
            <div class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <dt class="text-[10px] text-slate-400">最小间隔</dt>
              <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ detail.min_interval_s }}s</dd>
            </div>
            <div class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
              <dt class="text-[10px] text-slate-400">批处理</dt>
              <dd class="mt-0.5 text-xs font-medium" :class="detail.supports_batch ? 'text-emerald-600' : 'text-slate-400'">
                {{ detail.supports_batch ? '支持' : '不支持' }}
              </dd>
            </div>
          </dl>

          <div v-if="detail.roles_used?.length" class="mt-3 border-t border-slate-100 pt-3">
            <p class="text-[10px] text-slate-400">依赖的模型角色</p>
            <div class="mt-1.5 flex flex-wrap gap-1">
              <span
                v-for="role in detail.roles_used"
                :key="role"
                class="rounded bg-indigo-50 px-2 py-0.5 font-mono text-[11px] text-indigo-700"
              >
                {{ role }}
              </span>
            </div>
          </div>
        </section>

        <!-- Schema 区块 -->
        <section class="panel p-5">
          <h3 class="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">Schema</h3>

          <!-- 业务参数 Schema -->
          <div>
            <div class="mb-1.5 flex items-center justify-between">
              <p class="text-xs font-medium text-slate-600">业务参数（config_schema）</p>
              <div v-if="configSchemaText" class="flex items-center gap-1">
                <button
                  type="button"
                  class="rounded px-2 py-0.5 text-[11px] text-slate-500 hover:bg-slate-100"
                  @click="copyToClipboard(configSchemaText, 'config_schema 已复制')"
                >复制</button>
              </div>
            </div>
            <pre
              v-if="configSchemaText"
              class="max-h-48 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300"
            >{{ configSchemaText }}</pre>
            <p
              v-else
              class="rounded-lg border border-dashed border-slate-300 bg-slate-50 px-3 py-2 text-xs text-slate-500"
            >该 Agent 无可配置的业务参数</p>

            <template v-if="configDefaultsText">
              <p class="mt-2 text-[10px] text-slate-400">默认值</p>
              <pre class="mt-1 max-h-32 overflow-auto rounded-lg bg-slate-900 p-2 text-[10px] leading-4 text-slate-300">{{ configDefaultsText }}</pre>
            </template>
          </div>

          <div class="mt-4 border-t border-slate-100 pt-4">
            <div class="mb-1.5 flex items-center justify-between">
              <p class="text-xs font-medium text-slate-600">输入 Schema</p>
              <button
                type="button"
                class="rounded px-2 py-0.5 text-[11px] text-slate-500 hover:bg-slate-100"
                @click="copyToClipboard(inputSchemaText, 'input_schema 已复制')"
              >复制</button>
            </div>
            <pre class="max-h-48 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300">{{ inputSchemaText }}</pre>
          </div>

          <div class="mt-4 border-t border-slate-100 pt-4">
            <div class="mb-1.5 flex items-center justify-between">
              <p class="text-xs font-medium text-slate-600">输出 Schema</p>
              <button
                type="button"
                class="rounded px-2 py-0.5 text-[11px] text-slate-500 hover:bg-slate-100"
                @click="copyToClipboard(outputSchemaText, 'output_schema 已复制')"
              >复制</button>
            </div>
            <pre class="max-h-48 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300">{{ outputSchemaText }}</pre>
          </div>
        </section>

        <!-- 配置实例 -->
        <section class="panel p-5">
          <h3 class="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">配置实例</h3>
          <AgentConfigPanel :agent-id="selected" />
        </section>

        <!-- 运行记录 -->
        <section class="panel p-5">
          <h3 class="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">运行记录</h3>
          <AgentRunsPanel :agent-id="selected" />
        </section>
      </div>
    </main>

    <TaskCreateModal
      v-model:show="runVisible"
      :agent-id="selected"
      @created="handleCreated"
    />
  </div>
</template>
