<script setup lang="ts">
/**
 * Agent 配置实例面板（P2-D1 从 AgentConfigView 抽取）。
 *
 * - agentId 为空：展示全部配置（兼容旧 /agent-configs 页面）
 * - agentId 有值：只展示该 Agent 的配置，新建时预填并锁定 Agent
 * 业务参数由后端 config_schema 驱动 JsonSchemaForm 渲染。
 */
import { computed, ref, watch } from 'vue'
import {
  NButton,
  NDrawer,
  NDrawerContent,
  NForm,
  NFormItem,
  NInputNumber,
  NInput,
  NPopconfirm,
  NSelect,
  NSwitch,
  useMessage,
} from 'naive-ui'
import { useAgentQuery, useAgentsQuery, useAgentConfigsOfAgentQuery } from '@/api/queries/agents'
import {
  useAgentConfigsQuery,
  useCreateAgentConfigMutation,
  useDeleteAgentConfigMutation,
  useUpdateAgentConfigMutation,
} from '@/api/queries/agentConfigs'
import type { AgentConfigItem } from '@/api/agentConfigs'
import AppIcon from '@/components/AppIcon.vue'
import JsonSchemaForm from '@/components/common/JsonSchemaForm.vue'

const props = defineProps<{ agentId?: string | null }>()

const messageApi = useMessage()

const scopedAgentId = computed(() => props.agentId ?? null)
const allQuery = useAgentConfigsQuery()
const scopedQuery = useAgentConfigsOfAgentQuery(scopedAgentId)
const activeQuery = computed(() => (scopedAgentId.value ? scopedQuery : allQuery))

const agentsQuery = useAgentsQuery()
const createMut = useCreateAgentConfigMutation()
const updateMut = useUpdateAgentConfigMutation()
const deleteMut = useDeleteAgentConfigMutation()

const configs = computed(
  () => activeQuery.value.data.value?.items ?? ([] as AgentConfigItem[]),
)
const agents = computed(() => agentsQuery.data.value?.items ?? [])
const agentOptions = computed(() =>
  agents.value.map((a) => ({
    label: a.description ? `${a.name}（${a.description}）` : a.name,
    value: a.name,
  })),
)

const tierOptions = [
  { label: 'interactive 交互（实时）', value: 'interactive' },
  { label: 'background 后台', value: 'background' },
  { label: 'scheduled 定时（由调度中心管理）', value: 'scheduled' },
]

// ---- 创建 / 编辑 Drawer ----
const drawerOpen = ref(false)
const editingId = ref<string | null>(null)
const form = ref<{
  key: string
  name: string
  agent_id: string
  tier: string
  priority: number
  timeout_s: number
  enabled: boolean
  params: Record<string, unknown>
  modelOverridesJson: string
  scheduleJson: string
}>({
  key: '',
  name: '',
  agent_id: '',
  tier: 'background',
  priority: 0,
  timeout_s: 600,
  enabled: true,
  params: {},
  modelOverridesJson: '',
  scheduleJson: '',
})

const selectedAgentName = computed(() => form.value.agent_id || null)
const selectedAgentQuery = useAgentQuery(selectedAgentName)

const currentSchema = computed(
  () => (selectedAgentQuery.data.value?.config_schema as Record<string, unknown>) ?? {},
)
const currentDefaults = computed(
  () => (selectedAgentQuery.data.value?.config_defaults as Record<string, unknown>) ?? {},
)

// 切换 Agent 时重置参数为默认值；编辑回填时跳过
watch(selectedAgentName, (name) => {
  if (editingId.value) return
  form.value.params = name ? { ...currentDefaults.value } : {}
})

function openCreate(): void {
  editingId.value = null
  form.value = {
    key: '',
    name: '',
    agent_id: scopedAgentId.value ?? '',
    tier: 'background',
    priority: 0,
    timeout_s: 600,
    enabled: true,
    params: { ...currentDefaults.value },
    modelOverridesJson: '',
    scheduleJson: '',
  }
  drawerOpen.value = true
}

function openEdit(config: AgentConfigItem): void {
  editingId.value = config.id
  let params: Record<string, unknown> = {}
  try {
    params = JSON.parse(config.params_json) as Record<string, unknown>
  } catch {
    params = {}
  }
  let modelOverrides = ''
  try {
    modelOverrides = config.model_overrides_json ? JSON.stringify(JSON.parse(config.model_overrides_json), null, 2) : ''
  } catch {
    modelOverrides = config.model_overrides_json || ''
  }
  let schedule = ''
  try {
    schedule = config.schedule_json ? JSON.stringify(JSON.parse(config.schedule_json), null, 2) : ''
  } catch {
    schedule = config.schedule_json || ''
  }
  form.value = {
    key: config.key,
    name: config.name,
    agent_id: config.agent_id,
    tier: config.tier,
    priority: config.priority,
    timeout_s: config.timeout_s,
    enabled: config.enabled,
    params,
    modelOverridesJson: modelOverrides,
    scheduleJson: schedule,
  }
  drawerOpen.value = true
}

async function refresh(): Promise<void> {
  await activeQuery.value.refetch()
}

async function handleSave(): Promise<void> {
  // 验证可选 JSON 字段
  let modelOverrides: string | undefined = undefined
  if (form.value.modelOverridesJson.trim()) {
    try {
      JSON.parse(form.value.modelOverridesJson)
      modelOverrides = form.value.modelOverridesJson
    } catch {
      messageApi.error('模型覆盖 JSON 格式不合法')
      return
    }
  }
  let schedule: string | undefined = undefined
  if (form.value.scheduleJson.trim()) {
    try {
      JSON.parse(form.value.scheduleJson)
      schedule = form.value.scheduleJson
    } catch {
      messageApi.error('调度 JSON 格式不合法')
      return
    }
  }

  const commonPayload = {
    name: form.value.name,
    enabled: form.value.enabled,
    params: form.value.params,
    tier: form.value.tier,
    priority: form.value.priority,
    timeout_s: form.value.timeout_s,
    model_overrides_json: modelOverrides,
    schedule_json: schedule,
  }

  if (editingId.value) {
    await updateMut.mutateAsync({ id: editingId.value, payload: commonPayload })
    messageApi.success('配置已更新')
  } else {
    await createMut.mutateAsync({ key: form.value.key, agent_id: form.value.agent_id, ...commonPayload })
    messageApi.success('配置已创建')
  }
  drawerOpen.value = false
  await refresh()
}

async function handleDelete(id: string): Promise<void> {
  await deleteMut.mutateAsync(id)
  messageApi.success('配置已删除')
  await refresh()
}
</script>

<template>
  <div>
    <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
      <p class="text-xs text-slate-500">
        同一 Agent 可有多套运行时参数；业务参数由 config_schema 驱动渲染
      </p>
      <NButton size="small" secondary @click="openCreate">
        <template #icon><AppIcon name="plus" :size="14" /></template>
        新建配置
      </NButton>
    </div>

    <div
      v-if="!configs.length"
      class="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center"
    >
      <p class="text-sm font-medium text-slate-700">暂无配置实例</p>
      <p class="mt-1 text-xs text-slate-500">点击「新建配置」为该 Agent 创建一套运行参数</p>
    </div>

    <div v-else class="overflow-hidden rounded-xl border border-slate-200 bg-white">
      <table class="w-full text-sm">
        <thead class="bg-slate-50 text-left text-[11px] font-medium uppercase tracking-wide text-slate-500">
          <tr>
            <th class="px-4 py-2.5">配置</th>
            <th class="px-4 py-2.5">Agent</th>
            <th class="px-4 py-2.5">层级 / 优先级</th>
            <th class="px-4 py-2.5">超时</th>
            <th class="px-4 py-2.5">状态</th>
            <th class="px-4 py-2.5 text-right">操作</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          <tr v-for="c in configs" :key="c.id" class="transition hover:bg-slate-50">
            <td class="px-4 py-3">
              <div>
                <span class="font-medium text-slate-900">{{ c.name }}</span>
                <span class="ml-2 font-mono text-[10px] text-slate-400">{{ c.key }}</span>
              </div>
            </td>
            <td class="px-4 py-3">
              <span class="rounded bg-indigo-50 px-2 py-0.5 font-mono text-[11px] text-indigo-600">{{ c.agent_id }}</span>
            </td>
            <td class="px-4 py-3">
              <div class="flex items-center gap-1.5 text-xs">
                <span class="rounded bg-slate-100 px-1.5 py-0.5 text-slate-600">{{ c.tier }}</span>
                <span class="font-mono text-slate-400">· {{ c.priority }}</span>
              </div>
            </td>
            <td class="px-4 py-3 font-mono text-xs text-slate-600">{{ c.timeout_s }}s</td>
            <td class="px-4 py-3">
              <span class="inline-flex items-center gap-1 text-xs">
                <span class="h-1.5 w-1.5 rounded-full" :class="c.enabled ? 'bg-emerald-500' : 'bg-slate-300'" />
                <span :class="c.enabled ? 'text-emerald-700' : 'text-slate-400'">{{ c.enabled ? '启用' : '禁用' }}</span>
              </span>
            </td>
            <td class="px-4 py-3">
              <div class="flex items-center justify-end gap-1">
                <button
                  class="rounded px-2.5 py-1 text-[11px] text-slate-600 transition hover:bg-slate-100"
                  @click="openEdit(c)"
                >编辑</button>
                <NPopconfirm @positive-click="handleDelete(c.id)">
                  <template #trigger>
                    <button class="rounded px-2.5 py-1 text-[11px] text-rose-600 transition hover:bg-rose-50">
                      删除
                    </button>
                  </template>
                  确认删除此配置实例？
                </NPopconfirm>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <NDrawer v-model:show="drawerOpen" :width="560" placement="right">
      <NDrawerContent :title="editingId ? '编辑配置实例' : '新建配置实例'" closable>
        <NForm label-placement="left" label-width="140">
          <NFormItem label="Key" required>
            <NInput v-model:value="form.key" placeholder="web_archive_daily" :disabled="Boolean(editingId)" />
          </NFormItem>
          <NFormItem label="名称" required>
            <NInput v-model:value="form.name" placeholder="每日归档配置" />
          </NFormItem>
          <NFormItem label="Agent" required>
            <NSelect
              v-model:value="form.agent_id"
              :options="agentOptions"
              :disabled="Boolean(editingId) || Boolean(scopedAgentId)"
            />
          </NFormItem>
          <NFormItem label="启用"><NSwitch v-model:value="form.enabled" /></NFormItem>

          <div v-if="selectedAgentName" class="mt-2 rounded-lg border border-indigo-100 bg-indigo-50/40 p-3">
            <p class="text-xs font-medium text-indigo-700">业务参数（由该 Agent 的 config_schema 驱动）</p>
            <div class="mt-2">
              <JsonSchemaForm
                v-model:params="form.params"
                :schema="currentSchema"
                :defaults="currentDefaults"
              />
            </div>
          </div>

          <NFormItem label="层级" class="!mt-4">
            <NSelect v-model:value="form.tier" :options="tierOptions" />
          </NFormItem>
          <NFormItem label="优先级"><NInputNumber v-model:value="form.priority" :min="0" :max="100" /></NFormItem>
          <NFormItem label="超时（秒）"><NInputNumber v-model:value="form.timeout_s" :min="30" :max="86400" /></NFormItem>
          <NFormItem label="模型覆盖" class="!mt-4">
            <NInput
              v-model:value="form.modelOverridesJson"
              type="textarea"
              :autosize="{ minRows: 3, maxRows: 6 }"
              placeholder='{"chat": "fast", "general": "general-4b"}  留空=不覆盖'
            />
            <p class="mt-1 text-[10px] text-slate-400">覆盖该 Agent 运行时的角色锚点，key 为角色名（chat/fast/general/reasoning/embedding 等）</p>
          </NFormItem>
          <NFormItem label="调度 JSON">
            <NInput
              v-model:value="form.scheduleJson"
              type="textarea"
              :autosize="{ minRows: 3, maxRows: 6 }"
              placeholder='{"cron": "0 3 * * *", "timezone": "Asia/Shanghai"}  留空=不绑定调度'
            />
            <p class="mt-1 text-[10px] text-slate-400">仅作记录展示；实际调度由 /api/schedules 管理。</p>
          </NFormItem>
        </NForm>
        <div class="mt-6 flex justify-end gap-2">
          <button class="rounded-lg px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100" @click="drawerOpen = false">取消</button>
          <button
            class="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
            :disabled="createMut.isPending.value || updateMut.isPending.value"
            @click="handleSave"
          >{{ editingId ? '保存' : '创建' }}</button>
        </div>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>
