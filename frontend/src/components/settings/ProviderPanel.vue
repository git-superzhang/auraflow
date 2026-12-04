<script setup lang="ts">
/**
 * 提供商管理面板（P6 §7）：Provider 的增删改、连通性测试与健康灯。
 */
import { reactive, ref } from 'vue'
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
  useCreateProviderMutation,
  useDeleteProviderMutation,
  useProvidersQuery,
  useTestProviderMutation,
  useUpdateProviderMutation,
} from '@/api/providers'
import type { ProviderInfo } from '@/api/types'
import AppIcon from '@/components/AppIcon.vue'
import SettingRow from '@/components/SettingRow.vue'
import SettingsSection from '@/components/SettingsSection.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import type { Tone } from '@/utils/format'

const messageApi = useMessage()
const providersQuery = useProvidersQuery()
const createMutation = useCreateProviderMutation()
const updateMutation = useUpdateProviderMutation()
const deleteMutation = useDeleteProviderMutation()
const testMutation = useTestProviderMutation()

const typeOptions = [
  { label: 'Ollama', value: 'ollama' },
  { label: 'llama.cpp（OpenAI 兼容）', value: 'llamacpp' },
  { label: '云端 OpenAI 兼容', value: 'openai_compat' },
]

const showModal = ref(false)
const editingKey = ref<string | null>(null)
const form = reactive({
  key: '',
  name: '',
  type: 'llamacpp',
  base_url: '',
  api_key: '',
  enabled: true,
  timeout_s: 60,
})

function resetForm(): void {
  Object.assign(form, {
    key: '',
    name: '',
    type: 'llamacpp',
    base_url: '',
    api_key: '',
    enabled: true,
    timeout_s: 60,
  })
}

function openCreate(): void {
  editingKey.value = null
  resetForm()
  showModal.value = true
}

function openEdit(item: ProviderInfo): void {
  editingKey.value = item.key
  Object.assign(form, {
    key: item.key,
    name: item.name,
    type: item.type,
    base_url: item.base_url,
    api_key: '',
    enabled: item.enabled,
    timeout_s: item.timeout_s,
  })
  showModal.value = true
}

async function save(): Promise<void> {
  if (!form.name.trim() || !form.base_url.trim()) {
    messageApi.warning('请填写名称与地址')
    return
  }
  try {
    if (editingKey.value) {
      await updateMutation.mutateAsync({
        key: editingKey.value,
        payload: {
          name: form.name,
          type: form.type,
          base_url: form.base_url,
          api_key: form.api_key || null,
          enabled: form.enabled,
          timeout_s: form.timeout_s,
        },
      })
      messageApi.success('提供商已更新')
    } else {
      if (!form.key.trim()) {
        messageApi.warning('请填写 key')
        return
      }
      await createMutation.mutateAsync({ ...form, api_key: form.api_key || null })
      messageApi.success('提供商已创建')
    }
    showModal.value = false
  } catch (err) {
    messageApi.error(describeError(err))
  }
}

async function testProvider(key: string): Promise<void> {
  try {
    const result = await testMutation.mutateAsync(key)
    if (result.ok) {
      messageApi.success(
        `连接正常 · ${result.latency_ms}ms${result.model_count != null ? ` · ${result.model_count} 个候选模型` : ''}`,
      )
    } else {
      messageApi.error(result.error || '连接失败')
    }
  } catch (err) {
    messageApi.error(describeError(err))
  }
}

async function removeProvider(key: string): Promise<void> {
  try {
    await deleteMutation.mutateAsync(key)
    messageApi.success('提供商已删除')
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
  <SettingsSection id="providers" title="模型提供商" description="模型运行在哪里 · 支持 Ollama、llama.cpp 与云端 OpenAI 兼容协议">
    <template #actions>
      <NButton size="small" type="primary" @click="openCreate">
        <template #icon><AppIcon name="plus" :size="14" /></template>
        新增提供商
      </NButton>
    </template>

    <div v-if="providersQuery.isPending.value" class="divide-y divide-slate-100">
      <div v-for="index in 3" :key="index" class="h-14 animate-pulse bg-slate-50" />
    </div>
    <div v-else-if="providersQuery.error.value" class="px-4 py-3 text-xs text-rose-600">
      {{ describeError(providersQuery.error.value) }}
    </div>
    <p v-else-if="!providersQuery.data.value?.items.length" class="px-4 py-8 text-center text-xs text-slate-400">
      暂无提供商，先添加本地 llama.cpp 或云端供应商
    </p>
    <div v-else class="divide-y divide-slate-100">
      <SettingRow
        v-for="item in providersQuery.data.value.items"
        :key="item.key"
        :title="item.name"
        :description="`${item.key} · ${item.type} · ${item.base_url}`"
      >
        <div class="flex items-center gap-2">
          <StatusBadge :label="healthMeta(item.health).label" :tone="healthMeta(item.health).tone" dot />
          <span class="text-[11px] text-slate-400">{{ item.model_count }} 个模型</span>
          <NButton size="tiny" secondary :loading="testMutation.isPending.value" @click="testProvider(item.key)">
            测试
          </NButton>
          <NButton size="tiny" quaternary @click="openEdit(item)">编辑</NButton>
          <NButton size="tiny" quaternary type="error" @click="removeProvider(item.key)">删除</NButton>
        </div>
      </SettingRow>
    </div>

    <NModal v-model:show="showModal" preset="card" :title="editingKey ? '编辑提供商' : '新增提供商'" style="max-width: 520px">
      <div class="space-y-3">
        <label class="block text-xs text-slate-500">
          key（唯一标识）
          <NInput v-model:value="form.key" :disabled="Boolean(editingKey)" placeholder="local-llamacpp" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          名称
          <NInput v-model:value="form.name" placeholder="本地 llama.cpp（vulkan）" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          类型
          <NSelect v-model:value="form.type" :options="typeOptions" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          地址
          <NInput v-model:value="form.base_url" placeholder="http://127.0.0.1:8080" class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          API Key（可选，留空表示不修改）
          <NInput v-model:value="form.api_key" type="password" show-password-on="click" placeholder="sk-..." class="mt-1" />
        </label>
        <label class="block text-xs text-slate-500">
          超时（秒）
          <NInputNumber v-model:value="form.timeout_s" :min="1" :max="600" class="mt-1" />
        </label>
        <div class="flex items-center justify-between">
          <span class="text-xs text-slate-500">启用</span>
          <NSwitch v-model:value="form.enabled" />
        </div>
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
