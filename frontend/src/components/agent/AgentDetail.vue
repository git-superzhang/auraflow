<script setup lang="ts">
import { computed } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import type { AgentDetail } from '@/api/types'

const props = defineProps<{
  detail: AgentDetail | null
  loading: boolean
  error: string
}>()

const inputSchema = computed(() =>
  props.detail ? JSON.stringify(props.detail.input_schema, null, 2) : '',
)
const outputSchema = computed(() =>
  props.detail ? JSON.stringify(props.detail.output_schema, null, 2) : '',
)
/** P8：业务参数 Schema（驱动配置表单），空对象表示该 Agent 无业务参数。 */
const configSchema = computed(() => {
  const schema = props.detail?.config_schema ?? {}
  return Object.keys(schema).length ? JSON.stringify(schema, null, 2) : ''
})

const meta = computed(() => {
  if (!props.detail) return []
  return [
    { label: '分类', value: props.detail.category },
    { label: '版本', value: `v${props.detail.version}` },
    { label: '执行模式', value: props.detail.execution_mode },
    { label: '默认模型', value: props.detail.default_model_profile },
    { label: '资源等级', value: props.detail.resource_level },
    {
      label: '云端降级',
      value: props.detail.allow_cloud ? '允许' : '禁止',
    },
    {
      label: '预计耗时',
      value: `${(props.detail.estimated_duration_ms / 1000).toFixed(1)}s`,
    },
  ]
})
</script>

<template>
  <div class="space-y-5">
    <div v-if="loading" class="flex items-center gap-2 text-sm text-slate-500">
      <span class="h-4 w-4 animate-spin rounded-full border-2 border-slate-300 border-t-indigo-500" />
      加载 Agent 详情…
    </div>

    <div
      v-else-if="error"
      class="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700"
    >
      <AppIcon name="alert" :size="16" class="mt-0.5" />
      {{ error }}
    </div>

    <template v-else-if="detail">
      <div>
        <div class="flex items-center gap-2">
          <div class="flex h-10 w-10 items-center justify-center rounded-lg bg-indigo-50 text-indigo-600">
            <AppIcon name="agents" :size="20" />
          </div>
          <div>
            <h3 class="text-base font-semibold text-slate-900">{{ detail.name }}</h3>
            <p class="text-xs text-slate-500">{{ detail.description }}</p>
          </div>
        </div>
      </div>

      <dl class="grid grid-cols-2 gap-2">
        <div
          v-for="item in meta"
          :key="item.label"
          class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2"
        >
          <dt class="text-[11px] text-slate-400">{{ item.label }}</dt>
          <dd class="mt-0.5 text-xs font-medium text-slate-700">{{ item.value }}</dd>
        </div>
      </dl>

      <div>
        <p class="mb-1.5 text-xs font-semibold text-slate-600">业务参数 Schema（config_schema）</p>
        <pre v-if="configSchema" class="max-h-64 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300">{{ configSchema }}</pre>
        <p v-else class="rounded-lg border border-dashed border-slate-300 bg-slate-50 px-3 py-2 text-xs text-slate-500">
          该 Agent 无可配置的业务参数
        </p>
      </div>

      <div>
        <p class="mb-1.5 text-xs font-semibold text-slate-600">输入 Schema</p>
        <pre class="max-h-64 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300">{{ inputSchema }}</pre>
      </div>

      <div>
        <p class="mb-1.5 text-xs font-semibold text-slate-600">输出 Schema</p>
        <pre class="max-h-64 overflow-auto rounded-lg bg-ink-950 p-3 text-[11px] leading-5 text-slate-300">{{ outputSchema }}</pre>
      </div>
    </template>

    <div v-else class="text-sm text-slate-500">请选择一个 Agent 查看详情</div>
  </div>
</template>
