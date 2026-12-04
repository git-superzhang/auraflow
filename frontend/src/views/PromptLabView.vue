<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NButton, NDrawer, NDrawerContent, NForm, NFormItem, NInput, NSelect } from 'naive-ui'
import { useRouter } from 'vue-router'

import {
  listPromptVersions,
  rollbackPrompt,
  type PromptItem,
  type PromptVersionItem,
} from '@/api/prompts'
import {
  useCreatePromptMutation,
  useDeletePromptMutation,
  usePromptsQuery,
  useUpdatePromptMutation,
} from '@/api/queries/prompts'
import { useAgentsQuery } from '@/api/queries/agents'
import AppIcon from '@/components/AppIcon.vue'

const promptsQuery = usePromptsQuery()
const agentsQuery = useAgentsQuery()
const router = useRouter()
const createMut = useCreatePromptMutation()
const updateMut = useUpdatePromptMutation()
const deleteMut = useDeletePromptMutation()

const createDrawer = ref(false)
const editingId = ref<string | null>(null)
const editingForm = ref({
  key: '',
  name: '',
  agent_id: null as string | null,
  template: '',
  variables_json: '[]',
  tags: '[]',
})

const agentFilter = ref<string | null>(null)

const prompts = computed(() => promptsQuery.data.value?.items ?? [])
const agents = computed(() => agentsQuery.data.value?.items ?? [])
const agentOptions = computed(() =>
  agents.value.map((a) => ({ label: a.name, value: a.name })),
)
const filteredPrompts = computed(() =>
  agentFilter.value ? prompts.value.filter((p) => p.agent_id === agentFilter.value) : prompts.value,
)

async function openCreate() {
  editingId.value = null
  editingForm.value = { key: '', name: '', agent_id: null, template: '', variables_json: '[]', tags: '[]' }
  createDrawer.value = true
}
async function openEdit(id: string) {
  const item = prompts.value.find((p) => p.id === id)
  if (!item) return
  editingId.value = id
  editingForm.value = {
    key: item.key, name: item.name, agent_id: item.agent_id,
    template: item.template, variables_json: item.variables_json, tags: item.tags,
  }
  createDrawer.value = true
}
async function handleSave() {
  const payload = { ...editingForm.value }
  if (editingId.value) {
    await updateMut.mutateAsync({ id: editingId.value, payload })
  } else {
    await createMut.mutateAsync(payload)
  }
  createDrawer.value = false
  await promptsQuery.refetch()
}
async function handleDelete(id: string) {
  if (!confirm('确认删除？')) return
  await deleteMut.mutateAsync(id)
  await promptsQuery.refetch()
}

/* ---------------- P1-7：版本历史 / 回滚 ---------------- */

const versionsVisible = ref(false)
const versionsLoading = ref(false)
const versions = ref<PromptVersionItem[]>([])
const activePrompt = ref<PromptItem | null>(null)

async function openVersions(prompt: PromptItem): Promise<void> {
  activePrompt.value = prompt
  versionsVisible.value = true
  versionsLoading.value = true
  try {
    const result = await listPromptVersions(prompt.id)
    versions.value = result.items
  } finally {
    versionsLoading.value = false
  }
}

async function handleRollback(version: number): Promise<void> {
  if (!activePrompt.value) return
  if (!confirm(`确认回滚到 v${version}？回滚会生成一个新版本。`)) return
  await rollbackPrompt(activePrompt.value.id, version)
  await promptsQuery.refetch()
  const result = await listPromptVersions(activePrompt.value.id)
  versions.value = result.items
  const refreshed = prompts.value.find((p) => p.id === activePrompt.value?.id)
  if (refreshed) activePrompt.value = refreshed
}

function diffText(version: PromptVersionItem): string {
  const current = activePrompt.value?.template ?? ''
  if (version.template === current) return ''
  return version.template
}

onMounted(() => { void promptsQuery.refetch() })
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="mx-auto w-full max-w-7xl px-4 py-6 md:px-8">
      <!-- 标题栏 -->
      <div class="mb-5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 class="text-base font-semibold text-slate-800">Prompt 资产</h2>
          <p class="mt-1 text-xs text-slate-500">可版本化管理 · 与 Agent 绑定 · 批量对比实验</p>
        </div>
        <div class="flex items-center gap-2">
          <NButton secondary @click="openCreate">
            <template #icon><AppIcon name="plus" :size="14" /></template>
            新建 Prompt
          </NButton>
        </div>
      </div>

      <!-- 过滤器 -->
      <div class="mb-4 flex flex-wrap items-center gap-1.5">
        <button
          class="rounded-md px-2.5 py-1 text-xs transition"
          :class="!agentFilter ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'"
          @click="agentFilter = null"
        >全部</button>
        <button
          v-for="a in agents"
          :key="a.name"
          class="rounded-md px-2.5 py-1 text-xs transition"
          :class="agentFilter === a.name ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'"
          @click="agentFilter = a.name"
        >{{ a.name }}</button>
      </div>

      <!-- Prompt 卡片网格 -->
      <div v-if="!filteredPrompts.length && !promptsQuery.isPending.value" class="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center">
        <span class="text-3xl">📝</span>
        <p class="mt-3 text-sm font-medium text-slate-700">暂无 Prompt 资产</p>
        <p class="text-xs text-slate-500">点击"新建 Prompt"创建第一个</p>
      </div>

      <div v-else class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <div
          v-for="p in filteredPrompts"
          :key="p.id"
          class="group rounded-xl border border-slate-200 bg-white p-4 transition hover:shadow-md"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-2">
                <h4 class="truncate text-sm font-semibold text-slate-900">{{ p.name }}</h4>
                <span class="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">v{{ p.version }}</span>
              </div>
              <p class="mt-0.5 truncate font-mono text-[11px] text-slate-400">{{ p.key }}</p>
            </div>
            <span v-if="p.agent_id" class="rounded bg-indigo-50 px-2 py-0.5 font-mono text-[10px] text-indigo-600">{{ p.agent_id }}</span>
          </div>
          <div class="mt-3 rounded-lg bg-slate-50 p-2.5">
            <p class="line-clamp-4 text-xs text-slate-700 whitespace-pre-wrap">{{ p.template }}</p>
          </div>
          <div class="mt-3 flex items-center justify-between text-xs">
            <span class="text-slate-400">{{ p.updated_at?.slice(5, 16)?.replace('T', ' ') }}</span>
            <div class="flex items-center gap-1 opacity-0 transition group-hover:opacity-100">
              <button class="rounded px-2 py-1 text-slate-600 hover:bg-slate-100" @click="openVersions(p)">版本</button>
              <button class="rounded px-2 py-1 text-indigo-600 hover:bg-indigo-50" @click="openEdit(p.id)">编辑</button>
              <button class="rounded px-2 py-1 text-rose-600 hover:bg-rose-50" @click="handleDelete(p.id)">删除</button>
            </div>
          </div>
        </div>
      </div>

      <!-- Prompt Lab 实验对比入口 -->
      <div class="mt-10">
        <div class="mb-3 flex items-center justify-between">
          <h3 class="text-sm font-semibold text-slate-800">Prompt Lab · 实验对比</h3>
          <span class="text-xs text-slate-500">对比多份 Prompt 变体 / 模型在同一任务上的效果</span>
        </div>
        <div class="grid gap-4 sm:grid-cols-2">
          <button
            v-for="agent in agents.filter((a) => ['prompt_lab', 'model_benchmark'].includes(a.name))"
            :key="agent.name"
            class="group rounded-xl border border-slate-200 bg-gradient-to-br from-indigo-50/60 to-white p-6 text-left transition hover:border-indigo-300 hover:shadow-md"
            @click="router.push({ name: 'workflows' })"
          >
            <div class="flex items-center gap-3">
              <span class="text-2xl">{{ agent.name === 'prompt_lab' ? '🧪' : '📊' }}</span>
              <div>
                <h4 class="text-sm font-semibold text-slate-900">
                  {{ agent.name === 'prompt_lab' ? 'Prompt 变体对比' : '模型基准测试' }}
                </h4>
                <p class="text-[11px] text-slate-500">{{ agent.description }}</p>
              </div>
            </div>
            <div class="mt-3 flex items-center gap-1 text-[10px]">
              <span class="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">{{ agent.resource_class }}</span>
              <span v-if="agent.supports_batch" class="rounded bg-indigo-50 px-1.5 py-0.5 text-indigo-700">batch</span>
              <span class="ml-auto text-indigo-600">去编排运行 →</span>
            </div>
          </button>
        </div>
      </div>
    </div>

    <!-- 版本历史 Drawer -->
    <NDrawer v-model:show="versionsVisible" :width="560" placement="right">
      <NDrawerContent
        :title="activePrompt ? `版本历史 · ${activePrompt.key}` : '版本历史'"
        closable
      >
        <div v-if="versionsLoading" class="py-8 text-center text-xs text-slate-400">加载中…</div>
        <div v-else-if="!versions.length" class="py-8 text-center text-xs text-slate-400">
          暂无历史版本
        </div>
        <div v-else class="space-y-3">
          <div
            v-for="version in versions"
            :key="version.version"
            class="rounded-xl border border-slate-200 bg-white p-3"
          >
            <div class="flex items-center justify-between">
              <div class="flex items-center gap-2">
                <span class="font-mono text-xs font-semibold text-slate-800">v{{ version.version }}</span>
                <span
                  v-if="activePrompt && version.version === activePrompt.version"
                  class="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-700"
                >当前版本</span>
              </div>
              <button
                v-if="activePrompt && version.version !== activePrompt.version"
                class="rounded px-2 py-1 text-[11px] text-indigo-600 hover:bg-indigo-50"
                @click="handleRollback(version.version)"
              >回滚到此版本</button>
            </div>
            <p class="mt-1 text-[10px] text-slate-400">
              {{ version.created_at?.slice(0, 19)?.replace('T', ' ') }}
            </p>
            <pre class="mt-2 max-h-40 overflow-auto rounded-lg bg-slate-50 p-2 text-[11px] leading-5 whitespace-pre-wrap text-slate-700">{{ diffText(version) || version.template }}</pre>
          </div>
        </div>
      </NDrawerContent>
    </NDrawer>

    <!-- 新建/编辑 Drawer -->
    <NDrawer v-model:show="createDrawer" :width="480" placement="right">
      <NDrawerContent :title="editingId ? `编辑 Prompt · ${editingForm.key}` : '新建 Prompt'" closable>
        <NForm label-placement="left" label-width="100">
          <NFormItem label="Key" required>
            <NInput v-model:value="editingForm.key" :disabled="!!editingId" />
          </NFormItem>
          <NFormItem label="名称" required>
            <NInput v-model:value="editingForm.name" />
          </NFormItem>
          <NFormItem label="绑定 Agent">
            <NSelect v-model:value="editingForm.agent_id" :options="agentOptions" clearable />
          </NFormItem>
          <NFormItem label="模板" required>
            <NInput v-model:value="editingForm.template" type="textarea" :autosize="{ minRows: 6, maxRows: 20 }" />
          </NFormItem>
          <NFormItem label="变量 JSON">
            <NInput v-model:value="editingForm.variables_json" placeholder="[]" />
          </NFormItem>
          <NFormItem label="标签 JSON">
            <NInput v-model:value="editingForm.tags" placeholder="[]" />
          </NFormItem>
        </NForm>
        <div class="mt-6 flex justify-end gap-2">
          <button class="rounded-lg px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100" @click="createDrawer = false">取消</button>
          <button class="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50" :disabled="createMut.isPending.value || updateMut.isPending.value" @click="handleSave">
            {{ editingId ? '保存' : '创建' }}
          </button>
        </div>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>
