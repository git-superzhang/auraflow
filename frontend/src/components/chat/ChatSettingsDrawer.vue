<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NButton,
  NDrawer,
  NDrawerContent,
  NForm,
  NFormItem,
  NInputNumber,
  NSelect,
  NTabPane,
  NTabs,
  useMessage,
} from 'naive-ui'

import { describeError } from '@/api/client'
import { useModelsQuery } from '@/api/queries/models'
import {
  useResetSettingsMutation,
  useSettingsQuery,
  useUpdateSettingsMutation,
} from '@/api/queries/settings'
import type { RuntimeSettingsPayload } from '@/api/types'

const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{ (e: 'update:show', value: boolean): void }>()

const messageApi = useMessage()
const settingsQuery = useSettingsQuery()
const modelsQuery = useModelsQuery()
const updateMutation = useUpdateSettingsMutation()
const resetMutation = useResetSettingsMutation()

const form = ref<RuntimeSettingsPayload | null>(null)

function clone(value: RuntimeSettingsPayload): RuntimeSettingsPayload {
  return JSON.parse(JSON.stringify(value)) as RuntimeSettingsPayload
}

watch(
  () => settingsQuery.data.value,
  (data) => {
    if (data && !form.value) form.value = clone(data.current)
  },
  { immediate: true },
)

// 打开时以最新持久化值重置表单
watch(
  () => props.show,
  (visible) => {
    if (visible && settingsQuery.data.value) {
      form.value = clone(settingsQuery.data.value.current)
    }
  },
)

const busy = computed(() => updateMutation.isPending.value || resetMutation.isPending.value)

/** 按分组构建模型下拉（值为 profile_key 或 Ollama 名）。 */
const modelOptions = computed(() => {
  const data = modelsQuery.data.value
  if (!data) return []
  return data.group_order
    .filter((group) => (data.groups[group] ?? []).length > 0)
    .map((group) => ({
      type: 'group' as const,
      key: group,
      label: data.group_labels[group] ?? group,
      children: (data.groups[group] ?? []).map((model) => ({
        label: model.name,
        value: model.profile_key ?? model.name,
      })),
    }))
})

function close(): void {
  emit('update:show', false)
}

async function handleSave(): Promise<void> {
  if (!form.value) return
  try {
    const result = await updateMutation.mutateAsync({ payload: form.value })
    form.value = clone(result.current)
    messageApi.success('配置已保存并生效')
  } catch (err) {
    messageApi.error(describeError(err))
  }
}

async function handleReset(): Promise<void> {
  try {
    const result = await resetMutation.mutateAsync()
    form.value = clone(result.current)
    messageApi.success('已恢复默认配置')
  } catch (err) {
    messageApi.error(describeError(err))
  }
}
</script>

<template>
  <NDrawer :show="props.show" :width="420" @update:show="emit('update:show', $event)">
    <NDrawerContent title="对话配置" closable>
      <div v-if="settingsQuery.isPending.value" class="py-10 text-center text-sm text-slate-400">
        加载中…
      </div>
      <div
        v-else-if="settingsQuery.error.value"
        class="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
      >
        {{ describeError(settingsQuery.error.value) }}
      </div>
      <NForm v-else-if="form" label-placement="top" size="small">
        <NTabs type="segment" animated>
          <NTabPane name="model" tab="模型">
            <NFormItem label="对话模型（快路径直答 + 联网合成共用）">
              <NSelect v-model:value="form.model.chat.primary" :options="modelOptions" filterable />
            </NFormItem>
            <div class="grid grid-cols-2 gap-3">
              <NFormItem label="temperature">
                <NInputNumber v-model:value="form.model.temperature" :min="0" :max="2" :step="0.05" />
              </NFormItem>
              <NFormItem label="top_p">
                <NInputNumber v-model:value="form.model.top_p" :min="0" :max="1" :step="0.05" />
              </NFormItem>
              <NFormItem label="top_k">
                <NInputNumber v-model:value="form.model.top_k" :min="0" :max="200" :step="1" />
              </NFormItem>
              <NFormItem label="num_ctx">
                <NInputNumber v-model:value="form.model.num_ctx" :min="512" :max="131072" :step="512" />
              </NFormItem>
            </div>
          </NTabPane>

          <NTabPane name="search" tab="联网搜索">
            <div class="grid grid-cols-2 gap-3">
              <NFormItem label="单轮结果上限">
                <NInputNumber v-model:value="form.search.max_results" :min="1" :max="20" />
              </NFormItem>
              <NFormItem label="每轮抓取页数">
                <NInputNumber v-model:value="form.search.fetch_max_pages" :min="1" :max="20" />
              </NFormItem>
              <NFormItem label="抓取并发">
                <NInputNumber v-model:value="form.search.fetch_concurrency" :min="1" :max="10" />
              </NFormItem>
              <NFormItem label="抓取超时(s)">
                <NInputNumber v-model:value="form.search.fetch_timeout_s" :min="1" :max="60" :step="1" />
              </NFormItem>
              <NFormItem label="单页最大字数">
                <NInputNumber v-model:value="form.search.clean_max_chars_per_page" :min="200" :max="20000" :step="100" />
              </NFormItem>
              <NFormItem label="单页最小字数">
                <NInputNumber v-model:value="form.search.clean_min_chars_per_page" :min="0" :max="20000" :step="100" />
              </NFormItem>
              <NFormItem label="总上下文上限">
                <NInputNumber v-model:value="form.search.clean_total_context_max" :min="500" :max="100000" :step="500" />
              </NFormItem>
              <NFormItem label="分块大小">
                <NInputNumber v-model:value="form.search.chunk_size" :min="100" :max="2000" :step="50" />
              </NFormItem>
              <NFormItem label="分块重叠">
                <NInputNumber v-model:value="form.search.chunk_overlap" :min="0" :max="1000" :step="5" />
              </NFormItem>
              <NFormItem label="召回 Top-K">
                <NInputNumber v-model:value="form.search.retrieval_top_k" :min="1" :max="10" />
              </NFormItem>
              <NFormItem label="最低相关度">
                <NInputNumber v-model:value="form.search.retrieval_min_score" :min="0" :max="1" :step="0.05" />
              </NFormItem>
              <NFormItem label="最多搜索轮次">
                <NInputNumber v-model:value="form.search.max_rounds" :min="1" :max="5" />
              </NFormItem>
            </div>
          </NTabPane>
        </NTabs>
      </NForm>

      <template #footer>
        <div class="flex w-full items-center justify-between gap-2">
          <NButton size="small" quaternary :disabled="busy" @click="handleReset">
            恢复默认
          </NButton>
          <div class="flex gap-2">
            <NButton size="small" secondary :disabled="busy" @click="close">取消</NButton>
            <NButton size="small" type="primary" :loading="busy" @click="handleSave">保存</NButton>
          </div>
        </div>
      </template>
    </NDrawerContent>
  </NDrawer>
</template>
