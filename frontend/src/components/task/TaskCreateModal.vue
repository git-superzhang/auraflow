<script setup lang="ts">
/**
 * 通用任务创建弹窗（P1-1）。
 *
 * - Agent / Workflow 二选一
 * - Agent 模式：由 input_schema 驱动表单，保留高级 JSON 模式
 * - 支持 tier / priority / timeout / 单次定时 scheduled_at
 * - 可选配置实例（仅 Agent 模式）
 */
import { computed, ref, watch } from 'vue'
import {
  NButton,
  NDatePicker,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NSelect,
  NSwitch,
  useMessage,
} from 'naive-ui'

import { describeError } from '@/api/client'
import { useAgentConfigsOfAgentQuery, useAgentQuery, useAgentsQuery } from '@/api/queries/agents'
import { useWorkflowsQuery } from '@/api/queries/workflows'
import { useCreateTaskMutation, type TaskCreatePayload } from '@/api/queries/tasks'
import JsonSchemaForm from '@/components/common/JsonSchemaForm.vue'
import AppIcon from '@/components/AppIcon.vue'

const props = defineProps<{
  show: boolean
  agentId?: string | null
}>()
const emit = defineEmits<{
  'update:show': [value: boolean]
  created: [taskId: string]
}>()

const messageApi = useMessage()
const agentsQuery = useAgentsQuery()
const workflowsQuery = useWorkflowsQuery()
const createMut = useCreateTaskMutation()

// 模式：agent / workflow
const mode = ref<'agent' | 'workflow'>('agent')
const agentId = ref<string | null>(props.agentId ?? null)
const workflowId = ref<string | null>(null)
const tier = ref<'interactive' | 'background' | 'scheduled'>('background')
const priority = ref(0)
const timeoutS = ref(600)
const scheduledAt = ref<number | null>(null)
const configId = ref<string | null>(null)
const advanced = ref(false)
const advancedJson = ref('{}')
const formInput = ref<Record<string, unknown>>({})

const agentQuery = useAgentQuery(agentId)
const configsQuery = useAgentConfigsOfAgentQuery(agentId)

const agentOptions = computed(() => [
  ...(agentsQuery.data.value?.items ?? []).map((item) => ({
    label: item.description ? `${item.name}（${item.description}）` : item.name,
    value: item.name,
  })),
])
const workflowOptions = computed(() => [
  ...(workflowsQuery.data.value?.items ?? []).map((item) => ({
    label: item.description ? `${item.name}（${item.description}）` : item.name,
    value: item.id,
  })),
])
const configOptions = computed(() => [
  { label: '不使用配置实例', value: '' },
  ...(configsQuery.data.value?.items ?? []).map((item) => ({
    label: `${item.name}（${item.key}）`,
    value: item.id,
  })),
])

const inputSchema = computed(
  () => (agentQuery.data.value?.input_schema as Record<string, unknown>) ?? {},
)

function reset(): void {
  mode.value = props.agentId ? 'agent' : 'agent'
  agentId.value = props.agentId ?? null
  workflowId.value = null
  tier.value = 'background'
  priority.value = 0
  timeoutS.value = 600
  scheduledAt.value = null
  configId.value = null
  advanced.value = false
  advancedJson.value = '{}'
  formInput.value = {}
}

watch(
  () => props.show,
  (visible) => {
    if (visible) reset()
  },
)

watch(agentId, () => {
  configId.value = null
  formInput.value = {}
  advancedJson.value = '{}'
})

watch(tier, (value) => {
  if (value !== 'scheduled') scheduledAt.value = null
})

watch(mode, (v) => {
  if (v === 'agent') workflowId.value = null
  else agentId.value = props.agentId ?? null
})

function close(): void {
  emit('update:show', false)
}

function readInput(): Record<string, unknown> | null {
  if (!advanced.value) return { ...formInput.value }
  try {
    const parsed = JSON.parse(advancedJson.value || '{}')
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('输入必须是 JSON 对象')
    }
    return parsed as Record<string, unknown>
  } catch (error) {
    messageApi.error(error instanceof Error ? error.message : '高级 JSON 不合法')
    return null
  }
}

async function submit(): Promise<void> {
  if (mode.value === 'agent' && !agentId.value) {
    messageApi.error('请选择 Agent')
    return
  }
  if (mode.value === 'workflow' && !workflowId.value) {
    messageApi.error('请选择 Workflow')
    return
  }
  if (tier.value === 'scheduled' && !scheduledAt.value) {
    messageApi.error('定时任务必须选择执行时间')
    return
  }
  if (tier.value === 'scheduled' && scheduledAt.value && scheduledAt.value <= Date.now()) {
    messageApi.error('定时时间必须晚于当前时间')
    return
  }
  const input = readInput()
  if (input === null) return
  try {
    const payload: TaskCreatePayload = {
      input,
      tier: tier.value,
      timeout_s: timeoutS.value,
      priority: priority.value,
      scheduled_at:
        tier.value === 'scheduled' && scheduledAt.value
          ? new Date(scheduledAt.value).toISOString()
          : undefined,
    }
    if (mode.value === 'agent') {
      payload.agent_id = agentId.value ?? undefined
      if (configId.value) payload.config_id = configId.value
    } else {
      payload.workflow_id = workflowId.value ?? undefined
    }
    const summary = await createMut.mutateAsync(payload)
    messageApi.success(
      tier.value === 'scheduled' ? '定时任务已创建' : '任务已创建并进入队列',
    )
    emit('created', summary.task_id)
    close()
  } catch (error) {
    messageApi.error(describeError(error))
  }
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    :title="props.agentId ? `运行 ${props.agentId}` : '新建任务'"
    :style="{ width: '640px', maxWidth: '92vw' }"
    @update:show="(value: boolean) => emit('update:show', value)"
  >
    <NForm label-placement="left" label-width="112">
      <NFormItem label="目标" required>
        <NSelect
          v-if="!props.agentId"
          :value="mode"
          @update:value="(v: 'agent' | 'workflow') => mode = v"
          :options="[
            { label: 'Agent', value: 'agent' },
            { label: 'Workflow 编排', value: 'workflow' },
          ]"
        />
        <span v-else class="text-xs text-slate-400">锁定：Agent {{ props.agentId }}</span>
      </NFormItem>

      <NFormItem v-if="mode === 'agent'" label="Agent" required>
        <NSelect
          v-model:value="agentId"
          :options="agentOptions"
          :disabled="Boolean(props.agentId)"
          filterable
          placeholder="选择要运行的 Agent"
        />
      </NFormItem>

      <NFormItem v-if="mode === 'workflow'" label="Workflow" required>
        <NSelect
          v-model:value="workflowId"
          :options="workflowOptions"
          filterable
          placeholder="选择要运行的 Workflow"
        />
      </NFormItem>

      <NFormItem v-if="mode === 'agent'" label="配置实例">
        <NSelect
          v-model:value="configId"
          :options="configOptions"
          :disabled="!agentId"
          placeholder="可选：复用配置实例的业务参数"
        />
      </NFormItem>

      <div v-if="mode === 'agent'" class="grid grid-cols-2 gap-x-3">
        <NFormItem label="层级">
          <NSelect
            v-model:value="tier"
            :options="[
              { label: 'interactive 交互（实时）', value: 'interactive' },
              { label: 'background 后台', value: 'background' },
              { label: 'scheduled 单次定时', value: 'scheduled' },
            ]"
          />
        </NFormItem>
        <NFormItem label="优先级">
          <NInputNumber v-model:value="priority" :min="0" :max="100" class="w-full" />
        </NFormItem>
      </div>

      <NFormItem v-if="mode === 'workflow'" label="层级">
        <NSelect
          v-model:value="tier"
          :options="[
            { label: 'interactive 交互（实时）', value: 'interactive' },
            { label: 'background 后台', value: 'background' },
            { label: 'scheduled 单次定时', value: 'scheduled' },
          ]"
        />
      </NFormItem>

      <NFormItem v-if="tier === 'scheduled'" label="执行时间" required>
        <NDatePicker
          v-model:value="scheduledAt"
          type="datetime"
          clearable
          :is-date-disabled="(ts: number) => ts < Date.now() - 86_400_000"
          class="w-full"
        />
      </NFormItem>

      <NFormItem label="超时（秒）">
        <NInputNumber v-model:value="timeoutS" :min="30" :max="86400" class="w-44" />
      </NFormItem>

      <NFormItem v-if="mode === 'agent'" label="高级 JSON">
        <NSwitch v-model:value="advanced" />
        <span class="ml-2 text-[11px] text-slate-400">直接编辑任务 input，跳过 Schema 表单</span>
      </NFormItem>

      <div v-if="mode === 'agent' && advanced" class="rounded-lg border border-slate-200 bg-slate-50 p-3">
        <NInput
          v-model:value="advancedJson"
          type="textarea"
          :autosize="{ minRows: 8, maxRows: 20 }"
          placeholder="{}"
        />
      </div>

      <div v-else-if="mode === 'agent' && agentId" class="rounded-lg border border-indigo-100 bg-indigo-50/40 p-3">
        <p class="mb-2 text-xs font-medium text-indigo-700">任务输入（由 input_schema 驱动）</p>
        <JsonSchemaForm v-model:params="formInput" :schema="inputSchema" />
      </div>

      <div v-if="mode === 'workflow'" class="rounded-lg border border-slate-200 bg-slate-50 p-3">
        <p class="mb-2 text-xs text-slate-600">Workflow 运行无业务参数；input 留空，编排内部 config_id 在 Workflow 定义中固定。</p>
      </div>
    </NForm>

    <template #footer>
      <div class="flex items-center justify-end gap-2">
        <NButton quaternary @click="close">取消</NButton>
        <NButton type="primary" :loading="createMut.isPending.value" @click="submit">
          <template #icon><AppIcon name="send" :size="14" /></template>
          {{ tier === 'scheduled' ? '创建定时任务' : '立即运行' }}
        </NButton>
      </div>
    </template>
  </NModal>
</template>
