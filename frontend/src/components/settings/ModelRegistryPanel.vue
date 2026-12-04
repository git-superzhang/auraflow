<script setup lang="ts">
/**
 * 模型注册表面板（P6 §7）：模型显式注册 + 人工角色分类 + 注册测试。
 */
import { computed, reactive, ref } from 'vue'
import {
  NButton,
  NInput,
  NInputNumber,
  NModal,
  NSelect,
  NSwitch,
  useMessage,
} from 'naive-ui'

import { describeError } from '@/api/client'
import {
  useCreateRegisteredModelMutation,
  useDeleteRegisteredModelMutation,
  useImportCandidatesMutation,
  useRegisteredModelsQuery,
  useTestRegisteredModelMutation,
  useUpdateRegisteredModelMutation,
} from '@/api/modelRegistry'
import { useProvidersQuery } from '@/api/providers'
import type { CandidateModel } from '@/api/modelRegistry'
import type { ModelRole, RegisteredModelInfo } from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'
import SettingRow from '@/components/SettingRow.vue'
import SettingsSection from '@/components/SettingsSection.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import type { Tone } from '@/utils/format'

const messageApi = useMessage()
const registryQuery = useRegisteredModelsQuery()
const providersQuery = useProvidersQuery()
const createMutation = useCreateRegisteredModelMutation()
const updateMutation = useUpdateRegisteredModelMutation()
const deleteMutation = useDeleteRegisteredModelMutation()
const testMutation = useTestRegisteredModelMutation()
const candidatesMutation = useImportCandidatesMutation()

const roleOptions = [
  { label: '快模型 fast', value: 'fast' },
  { label: '通用 general', value: 'general' },
  { label: '推理 reasoning', value: 'reasoning' },
  { label: '向量 embedding', value: 'embedding' },
  { label: '决策 decision（d1router 专用，仅 /v1/systemone）', value: 'decision' },
  { label: '云端 cloud', value: 'cloud' },
  { label: '其他 other', value: 'other' },
]
const roleLabels: Record<string, string> = Object.fromEntries(
  roleOptions.map((item) => [item.value, item.label]),
)

/** capabilities 候选全集；后端无校验，接受任意逗号分隔字符串。
 *  Ollama / llama.cpp / cloud Provider 按自己支持的端点打标，供 warmup 与调度路由识别。 */
const capabilitiesOptions = [
  { label: 'chat（/api/chat 文本对话）', value: 'chat' },
  { label: 'completion（补全端点）', value: 'completion' },
  { label: 'stream（流式输出）', value: 'stream' },
  { label: 'embed（向量嵌入 /api/embed）', value: 'embed' },
  { label: 'embedding（同 embed，兼容别名）', value: 'embedding' },
  { label: 'generate（/api/generate 空 prompt 预热可用）', value: 'generate' },
  { label: 'decision（仅支持 /v1/systemone 决策模型，不能打 generate/chat 标签）', value: 'decision' },
]

const providerOptions = computed(() =>
  (providersQuery.data.value?.items ?? []).map((item) => ({
    label: `${item.name}（${item.key}）`,
    value: item.key,
  })),
)

const showModal = ref(false)
const editingKey = ref<string | null>(null)
const candidateOptions = ref<CandidateModel[]>([])
const form = reactive({
  key: '',
  provider_key: '',
  model_id: '',
  display_name: '',
  role: 'general' as ModelRole,
  tags: '',
  enabled: true,
  context: null as number | null,
  params_b: null as number | null,
  quant: '',
  dim: null as number | null,
  temperature: null as number | null,
  max_tokens: null as number | null,
  keep_alive: '',
  capabilities: [] as string[],
  slot_type: 'resident' as 'resident' | 'exclusive',
  provider_extra_json: '',
  input_cost_per_million: 0,
  output_cost_per_million: 0,
  notes: '',
})

const isEmbedding = computed(() => form.role === 'embedding')

const slotTypeOptions = [
  { label: '常驻槽 resident — 加载后常驻显存（默认）', value: 'resident' },
  { label: '互斥槽 exclusive — 全局容量受限，LRU 自动踢除（需 ollama/llamacpp）', value: 'exclusive' },
]

function resetForm(): void {
  Object.assign(form, {
    key: '',
    provider_key: providerOptions.value[0]?.value ?? '',
    model_id: '',
    display_name: '',
    role: 'general',
    tags: '',
    enabled: true,
    context: null,
    params_b: null,
    quant: '',
    dim: null,
    temperature: null,
    max_tokens: null,
    keep_alive: '',
    capabilities: [],
    slot_type: 'resident',
    provider_extra_json: '',
    input_cost_per_million: 0,
    output_cost_per_million: 0,
    notes: '',
  })
  candidateOptions.value = []
}

function openCreate(): void {
  editingKey.value = null
  resetForm()
  showModal.value = true
}

function openEdit(item: RegisteredModelInfo): void {
  editingKey.value = item.key
  Object.assign(form, {
    key: item.key,
    provider_key: item.provider_key,
    model_id: item.model_id,
    display_name: item.display_name,
    role: item.role,
    tags: item.tags.join(','),
    enabled: item.enabled,
    context: item.context,
    params_b: item.params_b ?? null,
    quant: item.quant ?? '',
    dim: item.dim,
    temperature: item.temperature,
    max_tokens: item.max_tokens,
    keep_alive: item.keep_alive ?? '',
    capabilities: [...(item.capabilities ?? [])],
    slot_type: item.slot_type ?? 'resident',
    provider_extra_json: item.provider_extra_json ?? '',
    input_cost_per_million: item.input_cost_per_million ?? 0,
    output_cost_per_million: item.output_cost_per_million ?? 0,
    notes: item.notes ?? '',
  })
  candidateOptions.value = []
  showModal.value = true
}

async function fetchCandidates(): Promise<void> {
  if (!form.provider_key) {
    messageApi.warning('请先选择提供商')
    return
  }
  try {
    const result = await candidatesMutation.mutateAsync(form.provider_key)
    candidateOptions.value = result.items
    messageApi.success(`拉取到 ${result.total} 个候选模型`)
  } catch (err) {
    messageApi.warning(`${describeError(err)}；可直接手工填写 model_id`)
  }
}

async function save(): Promise<void> {
  if (!form.provider_key || !form.model_id.trim()) {
    messageApi.warning('请选择提供商并填写 model_id')
    return
  }
  if (isEmbedding.value && !form.dim) {
    messageApi.warning('向量模型必须填写 dim')
    return
  }
  // 决定 capabilities：前端显式选择优先；留空则按角色给默认值（仅新建生效）
  // 后端字段是逗号分隔字符串，list→str 在 payload 里 join
  const capList = form.capabilities.filter(Boolean)
  const capabilitiesStr =
    capList.length > 0
      ? capList.join(',')
      : editingKey.value
        ? undefined  // 编辑时留空即不修改后端值
        : form.role === 'embedding'
          ? 'embed'
          : 'chat,stream'

  // 编辑时自动推断 clear_fields：可空字段用户留空 → 加入清空集合
  const clearFields: string[] = []
  if (editingKey.value) {
    if (!isEmbedding.value) clearFields.push('dim')
    if (!form.quant.trim()) clearFields.push('quant')
    if (!form.keep_alive.trim()) clearFields.push('keep_alive')
    if (!form.provider_extra_json.trim()) clearFields.push('provider_extra_json')
    if (!form.notes.trim()) clearFields.push('notes')
    if (form.params_b === null) clearFields.push('params_b')
    if (form.temperature === null) clearFields.push('temperature')
    if (form.max_tokens === null) clearFields.push('max_tokens')
    if (form.context === null) clearFields.push('context')
  }

  const payload = {
    provider_key: form.provider_key,
    model_id: form.model_id,
    display_name: form.display_name || form.model_id,
    role: form.role,
    tags: form.tags
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean),
    enabled: form.enabled,
    context: form.context ?? undefined,
    params_b: form.params_b ?? undefined,
    quant: form.quant.trim() || undefined,
    // null 在 PATCH 中默认表示不修改；从 embedding 改为其他角色时必须显式清空旧维度。
    dim: isEmbedding.value ? form.dim : undefined,
    clear_fields: clearFields,
    capabilities: capabilitiesStr,
    temperature: form.temperature ?? undefined,
    max_tokens: form.max_tokens ?? undefined,
    keep_alive: form.keep_alive.trim() || null,
    slot_type: form.slot_type,
    provider_extra_json: form.provider_extra_json.trim() || null,
    input_cost_per_million: form.input_cost_per_million,
    output_cost_per_million: form.output_cost_per_million,
    notes: form.notes.trim() || null,
  }
  try {
    if (editingKey.value) {
      await updateMutation.mutateAsync({ key: editingKey.value, payload })
      messageApi.success('注册模型已更新')
    } else {
      if (!form.key.trim()) {
        messageApi.warning('请填写 registry key')
        return
      }
      await createMutation.mutateAsync({ key: form.key, ...payload })
      messageApi.success('注册模型已创建')
    }
    showModal.value = false
  } catch (err) {
    messageApi.error(describeError(err))
  }
}

async function testModel(key: string): Promise<void> {
  try {
    const result = await testMutation.mutateAsync(key)
    if (result.ok) {
      messageApi.success(`注册测试通过 · ${result.latency_ms ?? '-'}ms${result.dim ? ` · dim=${result.dim}` : ''}`)
    } else {
      messageApi.error(result.error || result.reason || '注册测试失败')
    }
    await registryQuery.refetch()
  } catch (err) {
    messageApi.error(describeError(err))
  }
}

async function removeModel(key: string): Promise<void> {
  try {
    await deleteMutation.mutateAsync(key)
    messageApi.success('注册模型已删除')
  } catch (err) {
    messageApi.error(describeError(err))
  }
}

function healthMeta(health: string): { label: string; tone: Tone } {
  if (health === 'ok') return { label: '在线', tone: 'emerald' }
  if (health === 'down') return { label: '离线', tone: 'rose' }
  return { label: '未检测', tone: 'slate' }
}
</script>

<template>
  <SettingsSection id="registry" title="模型注册表" description="唯一真相源 · 注册时人工指定角色分类；未注册模型不参与调度">
    <template #actions>
      <NButton size="small" type="primary" @click="openCreate">
        <template #icon><AppIcon name="plus" :size="14" /></template>
        注册模型
      </NButton>
    </template>

    <div v-if="registryQuery.isPending.value" class="divide-y divide-slate-100">
      <div v-for="index in 4" :key="index" class="h-14 animate-pulse bg-slate-50" />
    </div>
    <div v-else-if="registryQuery.error.value" class="px-4 py-3 text-xs text-rose-600">
      {{ describeError(registryQuery.error.value) }}
    </div>
    <p v-else-if="!registryQuery.data.value?.items.length" class="px-4 py-8 text-center text-xs text-slate-400">
      暂无注册模型
    </p>
    <div v-else class="divide-y divide-slate-100">
      <SettingRow
        v-for="item in registryQuery.data.value.items"
        :key="item.key"
        :title="`${item.display_name} · ${item.key}`"
        :description="`${roleLabels[item.role] ?? item.role} · ${item.provider_key} · ${item.model_id}${item.capabilities.length ? ` · cap:${item.capabilities.join(',')}` : ''}${item.dim ? ` · dim=${item.dim}` : ''}`"
      >
        <div class="flex items-center gap-2">
          <StatusBadge :label="healthMeta(item.provider_health).label" :tone="healthMeta(item.provider_health).tone" dot />
          <StatusBadge v-if="!item.enabled" label="已禁用" tone="slate" />
          <NButton size="tiny" secondary :loading="testMutation.isPending.value" @click="testModel(item.key)">
            测试
          </NButton>
          <NButton size="tiny" quaternary @click="openEdit(item)">编辑</NButton>
          <NButton size="tiny" quaternary type="error" @click="removeModel(item.key)">删除</NButton>
        </div>
      </SettingRow>
    </div>

    <NModal v-model:show="showModal" preset="card" :title="editingKey ? '编辑注册模型' : '注册模型'" style="max-width: 560px">
      <div class="space-y-3">
        <label class="block text-xs text-slate-500">
          registry key（业务引用）
          <NInput v-model:value="form.key" :disabled="Boolean(editingKey)" placeholder="qwen3-4b-local" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          提供商
          <NSelect v-model:value="form.provider_key" :options="providerOptions" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          Provider 上的 model_id
          <div class="mt-1 flex gap-2">
            <NSelect
              v-if="candidateOptions.length"
              v-model:value="form.model_id"
              filterable
              tag
              :options="candidateOptions.map((item) => ({ label: item.display_name, value: item.model_id }))"
              class="flex-1"
            />
            <NInput v-else v-model:value="form.model_id" placeholder="qwen3-4b" class="flex-1" />
            <NButton secondary :loading="candidatesMutation.isPending.value" @click="fetchCandidates">拉取候选</NButton>
          </div>
        </label>
        <label class="block text-xs text-slate-500">
          展示名
          <NInput v-model:value="form.display_name" placeholder="Qwen3 4B（本地）" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          角色（人工分类）
          <NSelect v-model:value="form.role" :options="roleOptions" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          能力标签 capabilities（多选，逗号分隔；决定 warmup 与路由行为）
          <NSelect
            v-model:value="form.capabilities"
            :options="capabilitiesOptions"
            multiple
            filterable
            tag
            placeholder="留空时按角色自动补全：embedding→embed；其余→chat,stream"
            class="mt-1"
          />
          <span class="mt-1 block text-[11px] text-amber-600">
            decision 模型仅打 decision，不能同时打 chat/generate——否则 warmup 会尝试 /api/generate 并返回 400
          </span>
        </label>
        <label class="block text-xs text-slate-500">
          标签（逗号分隔）
          <NInput v-model:value="form.tags" placeholder="quality,report" class="mt-1" />
        </label>
        <div class="grid grid-cols-2 gap-3">
          <label class="block text-xs text-slate-500">
            上下文
            <NInputNumber v-model:value="form.context" :min="1" class="mt-1" />
          </label>
          <label class="block text-xs text-slate-500">
            参数量（B）
            <NInputNumber v-model:value="form.params_b" :min="0" :precision="1" placeholder="留空不修改" class="mt-1" />
          </label>
          <label class="block text-xs text-slate-500">
            量化（quant）
            <NInput v-model:value="form.quant" placeholder="Q4_K_M" class="mt-1" />
          </label>
          <label v-if="isEmbedding" class="block text-xs text-slate-500">
            向量维度（必填）
            <NInputNumber v-model:value="form.dim" :min="1" class="mt-1" />
          </label>
          <label class="block text-xs text-slate-500">
            temperature
            <NInputNumber v-model:value="form.temperature" :min="0" :max="2" :step="0.1" placeholder="留空不修改" class="mt-1" />
          </label>
          <label class="block text-xs text-slate-500">
            max_tokens
            <NInputNumber v-model:value="form.max_tokens" :min="1" placeholder="留空不修改" class="mt-1" />
          </label>
          <label class="block text-xs text-slate-500">
            输入单价（元 / 百万 Token）
            <NInputNumber v-model:value="form.input_cost_per_million" :min="0" :precision="4" class="mt-1" />
          </label>
          <label class="block text-xs text-slate-500">
            输出单价（元 / 百万 Token）
            <NInputNumber v-model:value="form.output_cost_per_million" :min="0" :precision="4" class="mt-1" />
          </label>
        </div>
        <label v-if="!isEmbedding" class="block text-xs text-slate-500">
          keep_alive（仅 Ollama 生效）
          <NInput v-model:value="form.keep_alive" placeholder="30m" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          槽口类型
          <NSelect v-model:value="form.slot_type" :options="slotTypeOptions" class="mt-1" />
          <span v-if="form.slot_type === 'exclusive'" class="mt-1 block text-[11px] text-amber-600">
            互斥槽需要 ollama/llamacpp Provider；非 lifecycle Provider 会被后端拒绝
          </span>
        </label>
        <label class="block text-xs text-slate-500">
          Provider 额外请求参数（JSON）
          <NInput
            v-model:value="form.provider_extra_json"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            placeholder='{"enable_thinking": true}'
            class="mt-1"
          />
          <span class="mt-1 block text-[11px] text-slate-400">
            透传到 Provider 请求体顶层。千问 qwen4-max 填 {"enable_thinking": true}；Ollama 也支持任意顶层字段
          </span>
        </label>
        <label class="block text-xs text-slate-500">
          备注 notes
          <NInput
            v-model:value="form.notes"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            placeholder="可选：人工备注，仅管理端可见"
            class="mt-1"
          />
        </label>
        <div class="flex items-center justify-between">
          <span class="text-xs text-slate-500">启用</span>
          <NSwitch v-model:value="form.enabled" />
        </div>
        <p v-if="editingKey" class="rounded bg-indigo-50 px-3 py-2 text-[11px] leading-5 text-indigo-600">
          编辑时留空可空字段（temperature / max_tokens / context / params_b / quant / keep_alive / notes / provider_extra_json）会显式清空后端值；未改动的字段保持原值不变。
        </p>
      </div>
      <template #footer>
        <div class="flex justify-end gap-2">
          <NButton @click="showModal = false">取消</NButton>
          <NButton type="primary" :loading="createMutation.isPending.value || updateMutation.isPending.value" @click="save">
            保存
          </NButton>
        </div>
      </template>
    </NModal>
  </SettingsSection>
</template>
