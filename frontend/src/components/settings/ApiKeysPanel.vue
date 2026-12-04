<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NDatePicker, NInput, NInputNumber, NSelect, NSwitch, NTag, useMessage } from 'naive-ui'

import { describeError } from '@/api/client'
import {
  useApiKeysQuery,
  useCreateApiKeyMutation,
  useRevokeApiKeyMutation,
  useUpdateApiKeyMutation,
  type ApiKeyInfo,
} from '@/api/apiKeys'

const message = useMessage()
const query = useApiKeysQuery()
const createMutation = useCreateApiKeyMutation()
const updateMutation = useUpdateApiKeyMutation()
const revokeMutation = useRevokeApiKeyMutation()

const name = ref('internal')
const subject = ref('')
const scopes = ref(['models:read', 'chat:write', 'embeddings:write', 'agents:run', 'runs:read'])
const rpm = ref(60)
const tpm = ref(0)
const concurrent = ref(2)
const budget = ref(0)
const budgetAmount = ref(0)
const budgetPeriod = ref<'day' | 'month' | 'total'>('month')
const budgetPolicy = ref<'reject' | 'local_only' | 'allow_overage'>('reject')
const expiresAt = ref<number | null>(null)
const allowedModels = ref<string[]>([])
const allowedAgents = ref<string[]>([])
const allowedWorkflows = ref<string[]>([])
const allowedTasks = ref<string[]>([])
const allowedTenants = ref<string[]>(['default'])
const createdSecret = ref('')

const budgetPeriodOptions = [
  { label: '按天 day', value: 'day' },
  { label: '按月 month', value: 'month' },
  { label: '累计 total', value: 'total' },
]
const budgetPolicyOptions = [
  { label: 'reject — 超限直接拒绝', value: 'reject' },
  { label: 'local_only — 超限仅允许本地回退', value: 'local_only' },
  { label: 'allow_overage — 允许超支（仅告警）', value: 'allow_overage' },
]

const scopeOptions = computed(() => (query.data.value?.scopes ?? []).map((value) => ({ label: value, value })))
const keys = computed(() => query.data.value?.items ?? [])

const example = computed(() => `curl http://localhost:8000/v1/chat/completions \\
  -H "Authorization: Bearer ${createdSecret.value || '<API_KEY>'}" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"general","messages":[{"role":"user","content":"hello"}]}'`)

async function createKey(): Promise<void> {
  if (!name.value.trim()) {
    message.warning('请填写 Key 名称')
    return
  }
  try {
    const row = await createMutation.mutateAsync({
      name: name.value.trim(),
      subject: subject.value.trim() || undefined,
      scopes: scopes.value,
      rpm_limit: rpm.value,
      tpm_limit: tpm.value,
      concurrent_limit: concurrent.value,
      token_budget: budget.value,
      budget_amount: budgetAmount.value,
      budget_period: budgetPeriod.value,
      budget_policy: budgetPolicy.value,
      expires_at: expiresAt.value ? new Date(expiresAt.value).toISOString() : null,
      allowed_models: allowedModels.value,
      allowed_agents: allowedAgents.value,
      allowed_workflows: allowedWorkflows.value,
      allowed_tasks: allowedTasks.value,
      allowed_tenants: allowedTenants.value,
    })
    createdSecret.value = row.api_key ?? ''
    message.success('Key 已创建；明文仅显示这一次')
  } catch (error) {
    message.error(describeError(error))
  }
}

async function toggleEnabled(row: ApiKeyInfo, enabled: boolean): Promise<void> {
  try {
    await updateMutation.mutateAsync({ id: row.id, payload: { enabled } })
    message.success(enabled ? '已启用' : '已停用')
  } catch (error) {
    message.error(describeError(error))
  }
}

async function revoke(row: ApiKeyInfo): Promise<void> {
  if (!window.confirm(`确定吊销 ${row.name}？使用该 Key 的调用将立即失败。`)) return
  try {
    await revokeMutation.mutateAsync(row.id)
    message.success('已吊销')
  } catch (error) {
    message.error(describeError(error))
  }
}

async function copySecret(): Promise<void> {
  await navigator.clipboard.writeText(createdSecret.value)
  message.success('已复制')
}
</script>

<template>
  <section id="api-keys" class="scroll-mt-6 rounded-xl border border-slate-200 bg-white p-5">
    <div class="mb-4 flex items-start justify-between gap-4">
      <div>
        <h2 class="text-base font-semibold text-slate-900">开放接口</h2>
        <p class="mt-1 text-xs text-slate-500">
          供可信内网系统调用 /v1。密钥仅创建时展示一次；管理员 JWT 不用于机器调用。
        </p>
      </div>
      <NButton size="small" :loading="query.isLoading.value" @click="query.refetch()">刷新</NButton>
    </div>

    <div class="mb-5 space-y-3 rounded-lg bg-slate-50 p-4">
      <div class="grid gap-3 md:grid-cols-3">
        <label class="text-xs text-slate-600">名称<NInput v-model:value="name" size="small" class="mt-1" /></label>
        <label class="text-xs text-slate-600">主体 subject（审计用）<NInput v-model:value="subject" size="small" placeholder="payment-service" class="mt-1" /></label>
        <label class="text-xs text-slate-600">过期时间<NDatePicker v-model:value="expiresAt" type="datetime" size="small" clearable class="mt-1 w-full" /></label>
      </div>
      <label class="text-xs text-slate-600">Scopes
        <NSelect v-model:value="scopes" multiple size="small" :options="scopeOptions" class="mt-1" />
      </label>
      <div class="grid gap-3 md:grid-cols-2">
        <label class="text-xs text-slate-600">允许模型（留空=全部）
          <NSelect v-model:value="allowedModels" multiple tag filterable size="small" placeholder="如 qwen3-4b-local" class="mt-1" />
        </label>
        <label class="text-xs text-slate-600">允许 Agent（留空=全部）
          <NSelect v-model:value="allowedAgents" multiple tag filterable size="small" placeholder="如 knowledge_mcp" class="mt-1" />
        </label>
        <label class="text-xs text-slate-600">允许 Workflow
          <NSelect v-model:value="allowedWorkflows" multiple tag filterable size="small" class="mt-1" />
        </label>
        <label class="text-xs text-slate-600">允许 Task 类型
          <NSelect v-model:value="allowedTasks" multiple tag filterable size="small" class="mt-1" />
        </label>
        <label class="text-xs text-slate-600">允许租户 tenants
          <NSelect v-model:value="allowedTenants" multiple tag filterable size="small" class="mt-1" />
        </label>
      </div>
      <div class="grid gap-3 md:grid-cols-4">
        <label class="text-xs text-slate-600">RPM<NInputNumber v-model:value="rpm" :min="0" size="small" class="mt-1 w-full" /></label>
        <label class="text-xs text-slate-600">TPM<NInputNumber v-model:value="tpm" :min="0" size="small" class="mt-1 w-full" /></label>
        <label class="text-xs text-slate-600">并发<NInputNumber v-model:value="concurrent" :min="0" size="small" class="mt-1 w-full" /></label>
        <label class="text-xs text-slate-600">Token 预算<NInputNumber v-model:value="budget" :min="0" size="small" class="mt-1 w-full" /></label>
      </div>
      <div class="grid gap-3 md:grid-cols-4">
        <label class="text-xs text-slate-600">金额预算（元）<NInputNumber v-model:value="budgetAmount" :min="0" :precision="4" size="small" class="mt-1" /></label>
        <label class="text-xs text-slate-600">预算周期<NSelect v-model:value="budgetPeriod" size="small" :options="budgetPeriodOptions" class="mt-1" /></label>
        <label class="text-xs text-slate-600">超限策略<NSelect v-model:value="budgetPolicy" size="small" :options="budgetPolicyOptions" class="mt-1" /></label>
        <div class="flex items-end"><NButton type="primary" size="small" :loading="createMutation.isPending.value" @click="createKey">创建 Key</NButton></div>
      </div>
    </div>

    <div v-if="createdSecret" class="mb-5 rounded-lg border border-amber-300 bg-amber-50 p-4">
      <p class="text-xs font-medium text-amber-900">请立即复制并安全保存；关闭此区域后无法再次查看明文。</p>
      <code class="mt-2 block break-all rounded bg-white p-2 text-xs">{{ createdSecret }}</code>
      <div class="mt-2 flex gap-2"><NButton size="tiny" @click="copySecret">复制 Key</NButton><NButton size="tiny" @click="createdSecret = ''">我已保存</NButton></div>
      <pre class="mt-3 overflow-x-auto rounded bg-slate-900 p-3 text-[11px] text-slate-100">{{ example }}</pre>
    </div>

    <div class="overflow-x-auto">
      <table class="w-full text-left text-xs">
        <thead class="text-slate-500"><tr><th class="py-2">名称 / 前缀</th><th>主体</th><th>Scopes / 范围</th><th>用量 / 预算</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="row in keys" :key="row.id" class="border-t border-slate-100">
            <td class="py-3 pr-3 font-medium text-slate-800">{{ row.name }}<div class="mt-1 font-mono text-slate-400">{{ row.key_prefix }}…</div></td>
            <td class="py-3 pr-3 text-slate-600">{{ row.subject || '—' }}<div v-if="row.expires_at" class="mt-1 text-[10px] text-slate-400">至 {{ row.expires_at }}</div></td>
            <td class="max-w-xs py-3 pr-3">
              <div class="flex flex-wrap gap-1">
                <NTag v-for="scope in row.scopes" :key="scope" size="tiny" class="mb-1 mr-1">{{ scope }}</NTag>
              </div>
              <div v-if="row.allowed_models.length || row.allowed_agents.length" class="mt-1 text-[10px] text-slate-400">
                <span v-if="row.allowed_models.length">models:{{ row.allowed_models.length }} </span>
                <span v-if="row.allowed_agents.length">agents:{{ row.allowed_agents.length }} </span>
                <span v-if="row.allowed_workflows.length">wf:{{ row.allowed_workflows.length }}</span>
              </div>
            </td>
            <td class="py-3 pr-3 text-slate-600">{{ row.spent_tokens }} tokens / ¥{{ row.spent_amount.toFixed(4) }}<div class="text-slate-400">RPM {{ row.rpm_limit || '∞' }} · 并发 {{ row.concurrent_limit || '∞' }}</div></td>
            <td class="py-3 pr-3">
              <div class="flex items-center gap-1">
                <NTag :type="row.enabled && !row.revoked_at ? 'success' : 'default'" size="small">{{ row.revoked_at ? '已吊销' : row.enabled ? '启用' : '停用' }}</NTag>
                <NSwitch
                  v-if="!row.revoked_at"
                  size="small"
                  :value="row.enabled"
                  @update:value="(v: boolean) => toggleEnabled(row, v)"
                />
              </div>
            </td>
            <td class="py-3"><NButton size="tiny" type="error" ghost :disabled="!!row.revoked_at" @click="revoke(row)">吊销</NButton></td>
          </tr>
          <tr v-if="!keys.length"><td colspan="6" class="py-6 text-center text-slate-400">尚无 API Key</td></tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
