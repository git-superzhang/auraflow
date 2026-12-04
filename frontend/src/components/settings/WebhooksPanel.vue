<script setup lang="ts">
/**
 * Webhook 管理：端点订阅、启停、一次性签名 secret、投递错误与手工重放。
 * 管理接口不回显 secret；编辑时留空表示保持原密钥。
 */
import { computed, reactive, ref } from 'vue'
import { NButton, NInput, NModal, NPopconfirm, NSelect, NSwitch, useMessage } from 'naive-ui'

import { describeError } from '@/api/client'
import {
  useCreateWebhookMutation,
  useDeleteWebhookMutation,
  useReplayWebhookMutation,
  useUpdateWebhookMutation,
  useWebhookDeliveriesQuery,
  useWebhookEndpointsQuery,
  type WebhookDelivery,
  type WebhookEndpoint,
} from '@/api/webhooks'
import AppIcon from '@/components/AppIcon.vue'
import SettingsSection from '@/components/SettingsSection.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import { formatDateTime, shortId, type Tone } from '@/utils/format'

const message = useMessage()
const endpointsQuery = useWebhookEndpointsQuery()
const createMutation = useCreateWebhookMutation()
const updateMutation = useUpdateWebhookMutation()
const replayMutation = useReplayWebhookMutation()
const deleteMutation = useDeleteWebhookMutation()

const eventOptions = [
  { label: '全部事件（*）', value: '*' },
  { label: 'Run 完成', value: 'run.completed' },
  { label: 'Run 失败', value: 'run.failed' },
  { label: 'Run 取消', value: 'run.cancelled' },
  { label: 'Workflow 完成', value: 'workflow.completed' },
  { label: 'Workflow 失败', value: 'workflow.failed' },
  { label: 'Workflow 取消', value: 'workflow.cancelled' },
]

const endpoints = computed(() => endpointsQuery.data.value?.items ?? [])
const deliveryFilter = ref('')
const deliveryEndpointId = computed(() => deliveryFilter.value || null)
const deliveriesQuery = useWebhookDeliveriesQuery(deliveryEndpointId)
const deliveries = computed(() => deliveriesQuery.data.value?.items ?? [])
const visibleDeliveries = computed(() => deliveries.value.slice(0, 30))
const endpointOptions = computed(() => [
  { label: '全部端点', value: '' },
  ...endpoints.value.map((row) => ({ label: row.name, value: row.id })),
])

const showEditor = ref(false)
const editingId = ref<string | null>(null)
const createdSecret = ref<{ name: string; secret: string } | null>(null)
const togglingId = ref<string | null>(null)
const replayingId = ref<string | null>(null)
const deliveriesEl = ref<HTMLElement | null>(null)
const form = reactive({
  name: '',
  url: '',
  events: [] as string[],
  enabled: true,
  secret: '',
})

function resetForm(): void {
  Object.assign(form, { name: '', url: '', events: [], enabled: true, secret: '' })
}

function openCreate(): void {
  editingId.value = null
  resetForm()
  showEditor.value = true
}

function openEdit(row: WebhookEndpoint): void {
  editingId.value = row.id
  Object.assign(form, {
    name: row.name,
    url: row.url,
    events: [...row.events],
    enabled: row.enabled,
    secret: '',
  })
  showEditor.value = true
}

function normalizeEvents(events: string[]): string[] {
  // 空数组与 * 都表示全部事件；显式选择 * 时不再保存冗余事件名。
  return events.includes('*') ? ['*'] : events
}

async function saveEndpoint(): Promise<void> {
  if (!form.name.trim() || !form.url.trim()) {
    message.warning('请填写名称与接收 URL')
    return
  }
  // secret 按原文保存，避免误删用户生成的首尾空格；空字符串才表示不设置/不轮换。
  const secret = form.secret
  const payload = {
    name: form.name.trim(),
    url: form.url.trim(),
    events: normalizeEvents(form.events),
    enabled: form.enabled,
    ...(secret ? { secret } : {}),
  }
  try {
    if (editingId.value) {
      await updateMutation.mutateAsync({ id: editingId.value, payload })
      message.success(secret ? '端点已更新，签名 secret 已轮换；明文不会再次回显' : '端点已更新')
    } else {
      const row = await createMutation.mutateAsync(payload)
      if (row.secret) createdSecret.value = { name: row.name, secret: row.secret }
      message.success('Webhook 已创建；签名 secret 仅显示这一次')
    }
    showEditor.value = false
    form.secret = ''
  } catch (error) {
    message.error(describeError(error))
  }
}

async function toggleEndpoint(row: WebhookEndpoint): Promise<void> {
  togglingId.value = row.id
  try {
    await updateMutation.mutateAsync({ id: row.id, payload: { enabled: !row.enabled } })
    message.success(row.enabled ? '端点已停用；历史投递记录保留' : '端点已启用')
  } catch (error) {
    message.error(describeError(error))
  } finally {
    togglingId.value = null
  }
}

function showDeliveries(endpointId: string): void {
  deliveryFilter.value = endpointId
  deliveriesEl.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function endpointName(endpointId: string): string {
  return endpoints.value.find((row) => row.id === endpointId)?.name ?? shortId(endpointId)
}

function endpointEnabled(endpointId: string): boolean {
  return endpoints.value.find((row) => row.id === endpointId)?.enabled ?? false
}

function eventsLabel(events: string[]): string {
  if (!events.length || events.includes('*')) return '全部事件'
  return events.map((event) => eventOptions.find((item) => item.value === event)?.label ?? event).join('、')
}

function deliveryMeta(status: string): { label: string; tone: Tone } {
  switch (status) {
    case 'succeeded':
      return { label: '成功', tone: 'emerald' }
    case 'pending':
      return { label: '待重试', tone: 'amber' }
    case 'dead':
      return { label: '已终止', tone: 'rose' }
    case 'failed':
      return { label: '失败', tone: 'rose' }
    default:
      return { label: status || '待发送', tone: 'slate' }
  }
}

async function replay(row: WebhookDelivery): Promise<void> {
  if (!endpointEnabled(row.endpoint_id)) {
    message.warning('端点已停用，请先启用后再重放')
    return
  }
  if (!window.confirm(`重放事件 ${row.event_id}？将生成一条新的投递记录，接收端应按 Idempotency-Key 去重。`)) {
    return
  }
  replayingId.value = row.id
  try {
    await replayMutation.mutateAsync(row.id)
    await deliveriesQuery.refetch()
    message.success('已重放；event_id 与 Idempotency-Key 保持不变')
  } catch (error) {
    message.error(describeError(error))
  } finally {
    replayingId.value = null
  }
}

async function copySecret(): Promise<void> {
  if (!createdSecret.value) return
  try {
    await navigator.clipboard.writeText(createdSecret.value.secret)
    message.success('已复制 secret')
  } catch (error) {
    message.error(`复制失败，请手动选择：${describeError(error)}`)
  }
}

async function deleteEndpoint(row: WebhookEndpoint): Promise<void> {
  try {
    await deleteMutation.mutateAsync(row.id)
    message.success('端点已删除；历史投递记录保留 30 天后自动清理')
  } catch (error) {
    message.error(describeError(error))
  }
}
</script>

<template>
  <SettingsSection
    id="webhooks"
    title="Webhook 回调"
    description="Run / Workflow 终态事件 · HMAC-SHA256 签名 · 失败退避重试与手工重放"
  >
    <template #actions>
      <NButton size="small" :loading="endpointsQuery.isFetching.value" @click="endpointsQuery.refetch()">
        <template #icon><AppIcon name="refresh" :size="14" /></template>
        刷新
      </NButton>
      <NButton size="small" type="primary" @click="openCreate">
        <template #icon><AppIcon name="plus" :size="14" /></template>
        新增端点
      </NButton>
    </template>

    <div v-if="createdSecret" class="border-b border-amber-200 bg-amber-50 px-4 py-3">
      <p class="text-xs font-medium text-amber-900">
        {{ createdSecret.name }} 的签名 secret 仅显示这一次，请立即复制并安全保存。
      </p>
      <code class="mt-2 block break-all rounded border border-amber-200 bg-white p-2 font-mono text-xs text-slate-800">
        {{ createdSecret.secret }}
      </code>
      <div class="mt-2 flex gap-2">
        <NButton size="tiny" @click="copySecret">复制 secret</NButton>
        <NButton size="tiny" @click="createdSecret = null">我已保存</NButton>
      </div>
    </div>

    <div v-if="endpointsQuery.isPending.value" class="divide-y divide-slate-100">
      <div v-for="index in 2" :key="index" class="h-16 animate-pulse bg-slate-50" />
    </div>
    <div v-else-if="endpointsQuery.error.value" class="px-4 py-3 text-xs text-rose-600">
      {{ describeError(endpointsQuery.error.value) }}
    </div>
    <p v-else-if="!endpoints.length" class="px-4 py-8 text-center text-xs text-slate-400">
      暂无 Webhook 端点。默认禁止内网地址；本地联调需显式配置 webhook.allow_private=true。
    </p>
    <div v-else class="overflow-x-auto">
      <table class="w-full text-left text-xs">
        <thead class="bg-slate-50 text-slate-500">
          <tr>
            <th class="px-4 py-2 font-medium">名称 / URL</th>
            <th class="px-3 py-2 font-medium">订阅事件</th>
            <th class="px-3 py-2 font-medium">状态</th>
            <th class="px-4 py-2 text-right font-medium">操作</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          <tr v-for="row in endpoints" :key="row.id" class="align-top">
            <td class="max-w-[320px] px-4 py-3">
              <p class="font-medium text-slate-800">{{ row.name }}</p>
              <p class="mt-1 break-all font-mono text-[11px] text-slate-400">{{ row.url }}</p>
            </td>
            <td class="max-w-[230px] px-3 py-3 text-slate-600" :title="eventsLabel(row.events)">
              {{ eventsLabel(row.events) }}
            </td>
            <td class="px-3 py-3">
              <StatusBadge
                :label="row.enabled ? '启用' : '停用'"
                :tone="row.enabled ? 'emerald' : 'slate'"
                dot
              />
            </td>
            <td class="px-4 py-3">
              <div class="flex justify-end gap-1.5">
                <NButton size="tiny" secondary @click="showDeliveries(row.id)">投递记录</NButton>
                <NButton size="tiny" quaternary @click="openEdit(row)">编辑</NButton>
                <NButton
                  size="tiny"
                  quaternary
                  :type="row.enabled ? 'error' : 'primary'"
                  :loading="togglingId === row.id"
                  @click="toggleEndpoint(row)"
                >
                  {{ row.enabled ? '停用' : '启用' }}
                </NButton>
                <NPopconfirm @positive-click="deleteEndpoint(row)">
                  <template #trigger>
                    <NButton size="tiny" quaternary type="error" :loading="deleteMutation.isPending.value">删除</NButton>
                  </template>
                  确认删除该端点？历史投递记录将保留 30 天。
                </NPopconfirm>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div ref="deliveriesEl" class="scroll-mt-4 border-t border-slate-200 bg-slate-50/70">
      <div class="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
        <div>
          <h3 class="text-xs font-semibold text-slate-700">投递记录</h3>
          <p class="mt-0.5 text-[11px] text-slate-400">
            最近 100 条，下方最多展示 30 条；错误原文悬停可查看。
          </p>
        </div>
        <div class="flex items-center gap-2">
          <NSelect
            v-model:value="deliveryFilter"
            size="tiny"
            :options="endpointOptions"
            class="w-44"
            aria-label="按端点筛选投递记录"
          />
          <NButton size="tiny" quaternary :loading="deliveriesQuery.isFetching.value" @click="deliveriesQuery.refetch()">
            刷新记录
          </NButton>
        </div>
      </div>

      <div v-if="deliveriesQuery.isPending.value" class="px-4 pb-4 text-xs text-slate-400">加载投递记录…</div>
      <div v-else-if="deliveriesQuery.error.value" class="px-4 pb-4 text-xs text-rose-600">
        {{ describeError(deliveriesQuery.error.value) }}
      </div>
      <p v-else-if="!deliveries.length" class="px-4 pb-5 text-center text-xs text-slate-400">暂无投递记录</p>
      <div v-else class="overflow-x-auto border-t border-slate-200 bg-white">
        <table class="w-full text-left text-[11px]">
          <thead class="text-slate-500">
            <tr>
              <th class="px-4 py-2 font-medium">时间 / 端点</th>
              <th class="px-3 py-2 font-medium">event_id / attempt</th>
              <th class="px-3 py-2 font-medium">状态</th>
              <th class="px-3 py-2 font-medium">HTTP / 错误</th>
              <th class="px-4 py-2 text-right font-medium">操作</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            <tr v-for="row in visibleDeliveries" :key="row.id" class="align-top">
              <td class="whitespace-nowrap px-4 py-2.5 text-slate-500">
                {{ formatDateTime(row.created_at) }}
                <div class="mt-0.5 max-w-[150px] truncate text-slate-400" :title="endpointName(row.endpoint_id)">
                  {{ endpointName(row.endpoint_id) }}
                </div>
              </td>
              <td class="px-3 py-2.5">
                <code class="font-mono text-slate-600" :title="row.event_id">{{ shortId(row.event_id, 12) }}</code>
                <span class="ml-1 text-slate-400">#{{ row.attempt }}</span>
              </td>
              <td class="px-3 py-2.5">
                <StatusBadge :label="deliveryMeta(row.status).label" :tone="deliveryMeta(row.status).tone" />
                <div v-if="row.status === 'pending' && row.next_retry_at" class="mt-1 whitespace-nowrap text-[10px] text-slate-400">
                  下次 {{ formatDateTime(row.next_retry_at) }}
                </div>
              </td>
              <td class="max-w-[280px] px-3 py-2.5 text-slate-500">
                <span v-if="row.response_status" class="font-mono">HTTP {{ row.response_status }}</span>
                <span v-else class="text-slate-300">—</span>
                <div v-if="row.last_error" class="mt-0.5 max-w-[260px] truncate text-rose-500" :title="row.last_error">
                  {{ row.last_error }}
                </div>
              </td>
              <td class="px-4 py-2.5 text-right">
                <NButton
                  size="tiny"
                  secondary
                  :loading="replayingId === row.id"
                  :disabled="!endpointEnabled(row.endpoint_id)"
                  :title="endpointEnabled(row.endpoint_id) ? '沿用原 event_id 新建一次投递' : '端点已停用'"
                  @click="replay(row)"
                >
                  重放
                </NButton>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <NModal
      v-model:show="showEditor"
      preset="card"
      :title="editingId ? '编辑 Webhook' : '新增 Webhook'"
      style="max-width: 560px"
    >
      <div class="space-y-3">
        <label class="block text-xs text-slate-500">
          名称
          <NInput v-model:value="form.name" placeholder="例如：内网任务通知" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          接收 URL
          <NInput v-model:value="form.url" placeholder="https://example.com/hooks/auraflow" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          订阅事件
          <NSelect
            v-model:value="form.events"
            multiple
            filterable
            tag
            :options="eventOptions"
            placeholder="留空表示全部事件，也可输入自定义事件名"
            class="mt-1"
          />
        </label>
        <label class="block text-xs text-slate-500">
          {{ editingId ? '轮换签名 secret（可选）' : '签名 secret（可选）' }}
          <NInput
            v-model:value="form.secret"
            type="password"
            show-password-on="click"
            :placeholder="editingId ? '留空保持不变；填写后更新，且不会回显' : '留空自动生成；仅创建时显示一次'"
            class="mt-1"
          />
        </label>
        <div class="flex items-center justify-between">
          <span class="text-xs text-slate-500">{{ editingId ? '启用端点' : '创建后立即启用' }}</span>
          <NSwitch v-model:value="form.enabled" />
        </div>
        <p class="rounded bg-slate-50 px-3 py-2 text-[11px] leading-5 text-slate-400">
          签名头为 X-AuraFlow-Signature，时间戳头为 X-AuraFlow-Timestamp；签名原文是
          <code>timestamp.event_id. + 原始请求体</code>。重放沿用 event_id，Idempotency-Key 也不变。
        </p>
      </div>
      <template #footer>
        <div class="flex justify-end gap-2">
          <NButton @click="showEditor = false">取消</NButton>
          <NButton
            type="primary"
            :loading="createMutation.isPending.value || updateMutation.isPending.value"
            @click="saveEndpoint"
          >
            保存
          </NButton>
        </div>
      </template>
    </NModal>
  </SettingsSection>
</template>
