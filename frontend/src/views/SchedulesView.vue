<script setup lang="ts">
/** 调度中心（P1-3）：Cron 计划、下次运行、启停、立即执行与重叠策略。 */
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NButton,
  NDatePicker,
  NDrawer,
  NDrawerContent,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NPopconfirm,
  NSelect,
  NSwitch,
  useMessage,
} from 'naive-ui'

import { describeError } from '@/api/client'
import { useAgentConfigsOfAgentQuery, useAgentsQuery } from '@/api/queries/agents'
import { useWorkflowsQuery } from '@/api/queries/workflows'
import {
  useCreateScheduleMutation,
  useDeleteScheduleMutation,
  useRunScheduleNowMutation,
  useSchedulesQuery,
  useUpdateScheduleMutation,
  type SchedulePayload,
} from '@/api/queries/schedules'
import type { ScheduleItem } from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'
import { formatDateTime, shortId } from '@/utils/format'

const messageApi = useMessage()
const router = useRouter()
const schedulesQuery = useSchedulesQuery()
const agentsQuery = useAgentsQuery()
const workflowsQuery = useWorkflowsQuery()
const createMut = useCreateScheduleMutation()
const updateMut = useUpdateScheduleMutation()
const deleteMut = useDeleteScheduleMutation()
const runNowMut = useRunScheduleNowMutation()

const drawerOpen = ref(false)
const editingId = ref<string | null>(null)
// mode: 'agent' | 'workflow' — Agent 与 Workflow 二选一
const mode = ref<'agent' | 'workflow'>('agent')
const form = ref({
  agent_id: '',
  workflow_id: '',
  config_key: null as string | null,
  cron: '0 3 * * *',
  timezone: 'Asia/Shanghai',
  overlap_policy: 'skip' as 'skip' | 'queue',
  tier: 'background' as 'interactive' | 'background' | 'scheduled',
  priority: 0,
  timeout_s: 600,
  inputJson: '{}',
  windowStart: null as number | null,
  windowEnd: null as number | null,
})

const scopedAgent = computed(() => form.value.agent_id || null)
const configsQuery = useAgentConfigsOfAgentQuery(scopedAgent)

const schedules = computed(() => schedulesQuery.data.value?.items ?? [])
const agentOptions = computed(() =>
  (agentsQuery.data.value?.items ?? []).map((agent) => ({
    label: agent.description ? `${agent.name}（${agent.description}）` : agent.name,
    value: agent.name,
  })),
)
const workflowOptions = computed(() =>
  (workflowsQuery.data.value?.items ?? []).map((wf) => ({
    label: wf.description ? `${wf.name}（${wf.description}）` : wf.name,
    value: wf.id,
  })),
)
const configOptions = computed(() => [
  { label: '不使用配置实例', value: '' },
  ...(configsQuery.data.value?.items ?? []).map((item) => ({
    label: `${item.name}（${item.key}）`,
    value: item.key,
  })),
])

watch(mode, (v) => {
  if (v === 'agent') form.value.workflow_id = ''
  else form.value.agent_id = ''
})

function openCreate(): void {
  editingId.value = null
  mode.value = 'agent'
  form.value = {
    agent_id: '',
    workflow_id: '',
    config_key: null,
    cron: '0 3 * * *',
    timezone: 'Asia/Shanghai',
    overlap_policy: 'skip',
    tier: 'background',
    priority: 0,
    timeout_s: 600,
    inputJson: '{}',
    windowStart: null,
    windowEnd: null,
  }
  drawerOpen.value = true
}

function openEdit(row: ScheduleItem): void {
  editingId.value = row.id
  // 判断模式
  if (row.agent_id) {
    mode.value = 'agent'
  } else if (row.workflow_id) {
    mode.value = 'workflow'
  } else {
    mode.value = 'agent'
  }
  form.value = {
    agent_id: row.agent_id ?? '',
    workflow_id: row.workflow_id ?? '',
    config_key: row.config_key,
    cron: row.cron,
    timezone: row.timezone,
    overlap_policy: row.overlap_policy,
    tier: (row.tier as 'interactive' | 'background' | 'scheduled') ?? 'background',
    priority: row.priority,
    timeout_s: row.timeout_s,
    inputJson: JSON.stringify(row.input ?? {}, null, 2),
    windowStart: row.window_start ? new Date(row.window_start).getTime() : null,
    windowEnd: row.window_end ? new Date(row.window_end).getTime() : null,
  }
  drawerOpen.value = true
}

async function save(): Promise<void> {
  if (!form.value.cron.trim()) {
    messageApi.error('cron 必填')
    return
  }
  if (mode.value === 'agent' && !form.value.agent_id) {
    messageApi.error('请选择 Agent')
    return
  }
  if (mode.value === 'workflow' && !form.value.workflow_id) {
    messageApi.error('请选择 Workflow')
    return
  }
  let input: Record<string, unknown> = {}
  try {
    const parsed = JSON.parse(form.value.inputJson || '{}')
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('输入必须是 JSON 对象')
    }
    input = parsed as Record<string, unknown>
  } catch (error) {
    messageApi.error(error instanceof Error ? error.message : '输入 JSON 不合法')
    return
  }
  const payload: SchedulePayload = {
    cron: form.value.cron.trim(),
    timezone: form.value.timezone,
    overlap_policy: form.value.overlap_policy,
    tier: form.value.tier,
    priority: form.value.priority,
    timeout_s: form.value.timeout_s,
    input,
    // Agent 模式提交 agent_id + config_key；Workflow 模式提交 workflow_id
    agent_id: mode.value === 'agent' ? form.value.agent_id : undefined,
    config_key: mode.value === 'agent' ? form.value.config_key || null : undefined,
    workflow_id: mode.value === 'workflow' ? form.value.workflow_id : undefined,
    window_start: form.value.windowStart ? new Date(form.value.windowStart).toISOString() : null,
    window_end: form.value.windowEnd ? new Date(form.value.windowEnd).toISOString() : null,
  }
  try {
    if (editingId.value) {
      await updateMut.mutateAsync({ id: editingId.value, payload })
      messageApi.success('调度计划已更新')
    } else {
      await createMut.mutateAsync(payload)
      messageApi.success('调度计划已创建')
    }
    drawerOpen.value = false
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

async function toggle(row: ScheduleItem, enabled: boolean): Promise<void> {
  try {
    await updateMut.mutateAsync({ id: row.id, payload: { enabled } })
    messageApi.success(enabled ? '已启用' : '已暂停')
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

async function runNow(row: ScheduleItem): Promise<void> {
  try {
    const result = await runNowMut.mutateAsync(row.id)
    if (result.task_id) {
      messageApi.success('已触发，正在打开任务详情…')
      await router.push({ name: 'task-detail', params: { taskId: result.task_id } })
    } else {
      messageApi.warning(`触发结果：${result.status}`)
    }
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

async function remove(row: ScheduleItem): Promise<void> {
  try {
    await deleteMut.mutateAsync(row.id)
    messageApi.success('调度计划已删除')
  } catch (error) {
    messageApi.error(describeError(error))
  }
}
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="mx-auto w-full max-w-6xl px-4 py-6 md:px-8">
      <div class="mb-5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 class="text-base font-semibold text-slate-800">调度中心</h2>
          <p class="mt-1 text-xs text-slate-500">
            周期计划（Cron）· DB 为真相源 · 默认错过不补跑、重叠跳过
          </p>
        </div>
        <div class="flex items-center gap-2">
          <NButton quaternary :loading="schedulesQuery.isFetching.value" @click="schedulesQuery.refetch()">
            <template #icon><AppIcon name="refresh" :size="14" /></template>
            刷新
          </NButton>
          <NButton type="primary" @click="openCreate">
            <template #icon><AppIcon name="plus" :size="14" /></template>
            新建计划
          </NButton>
        </div>
      </div>

      <div
        v-if="schedulesQuery.error.value"
        class="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
      >
        {{ describeError(schedulesQuery.error.value) }}
      </div>

      <div
        v-else-if="!schedules.length && !schedulesQuery.isPending.value"
        class="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-16 text-center"
      >
        <AppIcon name="history" :size="28" class="mx-auto text-slate-300" />
        <p class="mt-3 text-sm font-medium text-slate-700">暂无调度计划</p>
        <p class="mt-1 text-xs text-slate-500">创建 cron 计划后，停止/重启服务仍会按 DB 配置恢复</p>
      </div>

      <div v-else class="overflow-hidden rounded-xl border border-slate-200 bg-white">
        <table class="w-full text-sm">
          <thead class="bg-slate-50 text-left text-[11px] font-medium uppercase tracking-wide text-slate-500">
            <tr>
              <th class="px-4 py-2.5">Agent / Workflow</th>
              <th class="px-4 py-2.5">Cron</th>
              <th class="px-4 py-2.5">时区 / 重叠</th>
              <th class="px-4 py-2.5">下次运行</th>
              <th class="px-4 py-2.5">上次运行</th>
              <th class="px-4 py-2.5">状态</th>
              <th class="px-4 py-2.5 text-right">操作</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            <tr v-for="row in schedules" :key="row.id" class="transition hover:bg-slate-50">
              <td class="px-4 py-3">
                <div class="font-medium text-slate-800">{{ row.agent_id || row.workflow_id }}</div>
                <div v-if="row.config_key" class="font-mono text-[10px] text-slate-400">{{ row.config_key }}</div>
              </td>
              <td class="px-4 py-3 font-mono text-xs text-slate-600">{{ row.cron }}</td>
              <td class="px-4 py-3 text-xs text-slate-500">
                <div>{{ row.timezone }}</div>
                <div class="text-[10px] text-slate-400">{{ row.overlap_policy === 'skip' ? '重叠跳过' : '重叠排队' }}</div>
              </td>
              <td class="px-4 py-3 text-xs text-slate-600">{{ formatDateTime(row.next_run_at) }}</td>
              <td class="px-4 py-3 text-xs text-slate-500">
                <div>{{ formatDateTime(row.last_run_at) }}</div>
                <button
                  v-if="row.last_task_id"
                  type="button"
                  class="font-mono text-[10px] text-indigo-500 hover:text-indigo-700 hover:underline"
                  :title="row.last_task_id"
                  @click="router.push({ name: 'task-detail', params: { taskId: row.last_task_id } })"
                >{{ shortId(row.last_task_id, 12) }}</button>
              </td>
              <td class="px-4 py-3">
                <NSwitch :value="row.enabled" size="small" @update:value="(v: boolean) => toggle(row, v)" />
              </td>
              <td class="px-4 py-3">
                <div class="flex items-center justify-end gap-1">
                  <button class="rounded px-2 py-1 text-[11px] text-indigo-600 hover:bg-indigo-50" @click="runNow(row)">立即执行</button>
                  <button class="rounded px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-100" @click="openEdit(row)">编辑</button>
                  <NPopconfirm @positive-click="remove(row)">
                    <template #trigger>
                      <button class="rounded px-2 py-1 text-[11px] text-rose-600 hover:bg-rose-50">删除</button>
                    </template>
                    确认删除该调度计划？
                  </NPopconfirm>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <NDrawer v-model:show="drawerOpen" :width="600" placement="right">
      <NDrawerContent :title="editingId ? '编辑调度计划' : '新建调度计划'" closable>
        <NForm label-placement="left" label-width="120">
          <NFormItem label="目标类型" required>
            <NSelect
              :value="mode"
              :disabled="Boolean(editingId)"
              @update:value="(v: 'agent' | 'workflow') => mode = v"
              :options="[
                { label: 'Agent（直接运行）', value: 'agent' },
                { label: 'Workflow（编排）', value: 'workflow' },
              ]"
            />
          </NFormItem>
          <NFormItem v-if="mode === 'agent'" label="Agent" required>
            <NSelect
              v-model:value="form.agent_id"
              :options="agentOptions"
              :disabled="Boolean(editingId)"
              filterable
            />
          </NFormItem>
          <NFormItem v-if="mode === 'workflow'" label="Workflow" required>
            <NSelect
              v-model:value="form.workflow_id"
              :options="workflowOptions"
              :disabled="Boolean(editingId)"
              filterable
            />
          </NFormItem>
          <NFormItem v-if="mode === 'agent'" label="配置实例">
            <NSelect v-model:value="form.config_key" :options="configOptions" clearable />
          </NFormItem>
          <NFormItem label="Cron" required>
            <NInput v-model:value="form.cron" placeholder="0 3 * * *" />
            <p class="mt-1 text-[10px] text-slate-400">5 段：分 时 日 月 周（示例：0 3 * * * 每天 03:00）</p>
          </NFormItem>
          <NFormItem label="时区">
            <NInput v-model:value="form.timezone" placeholder="Asia/Shanghai" />
          </NFormItem>
          <NFormItem label="重叠策略">
            <NSelect
              v-model:value="form.overlap_policy"
              :options="[
                { label: '跳过（上一任务未结束）', value: 'skip' },
                { label: '排队执行', value: 'queue' },
              ]"
            />
          </NFormItem>
          <NFormItem label="层级">
            <NSelect
              v-model:value="form.tier"
              :options="[
                { label: 'background 后台（默认）', value: 'background' },
                { label: 'scheduled 定时层', value: 'scheduled' },
                { label: 'interactive 交互', value: 'interactive' },
              ]"
            />
          </NFormItem>
          <NFormItem label="优先级"><NInputNumber v-model:value="form.priority" :min="0" :max="100" /></NFormItem>
          <NFormItem label="超时（秒）"><NInputNumber v-model:value="form.timeout_s" :min="30" :max="86400" /></NFormItem>
          <NFormItem label="任务输入 JSON">
            <NInput v-model:value="form.inputJson" type="textarea" :autosize="{ minRows: 5, maxRows: 16 }" />
          </NFormItem>
          <NFormItem label="运行窗口起点">
            <NDatePicker
              v-model:value="form.windowStart"
              type="datetime"
              clearable
              placeholder="可选：窗口内才调度"
              class="w-full"
            />
          </NFormItem>
          <NFormItem label="运行窗口终点">
            <NDatePicker
              v-model:value="form.windowEnd"
              type="datetime"
              clearable
              placeholder="可选：窗口内才调度"
              class="w-full"
            />
            <p class="mt-1 text-[10px] text-slate-400">仅在起点或终点非空时生效；留空表示不限制时间窗口</p>
          </NFormItem>
        </NForm>
        <div class="mt-6 flex justify-end gap-2">
          <NButton quaternary @click="drawerOpen = false">取消</NButton>
          <NButton type="primary" :loading="createMut.isPending.value || updateMut.isPending.value" @click="save">
            {{ editingId ? '保存' : '创建' }}
          </NButton>
        </div>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>
