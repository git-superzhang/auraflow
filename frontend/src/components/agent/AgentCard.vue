<script setup lang="ts">
import { computed } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import type { AgentSpec } from '@/api/types'

const props = defineProps<{ agent: AgentSpec; active?: boolean }>()
defineEmits<{ (e: 'select', name: string): void }>()

const modeLabel = computed(() => {
  switch (props.agent.execution_mode) {
    case 'sync':
      return '同步'
    case 'async':
      return '异步'
    default:
      return '同步 + 异步'
  }
})

const resourceLabel = computed(() => {
  switch (props.agent.resource_level) {
    case 'high':
      return '高资源'
    case 'medium':
      return '中资源'
    default:
      return '低资源'
  }
})

const durationLabel = computed(() =>
  props.agent.estimated_duration_ms >= 1000
    ? `约 ${(props.agent.estimated_duration_ms / 1000).toFixed(1)}s`
    : `约 ${props.agent.estimated_duration_ms}ms`,
)
</script>

<template>
  <button
    type="button"
    class="group flex h-full flex-col rounded-xl border bg-white p-4 text-left shadow-card transition hover:-translate-y-0.5 hover:border-indigo-200 hover:shadow-lg"
    :class="active ? 'border-indigo-300 ring-2 ring-indigo-100' : 'border-slate-200'"
    @click="$emit('select', agent.name)"
  >
    <div class="flex items-start justify-between gap-2">
      <div class="flex items-center gap-2">
        <div
          class="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-50 text-indigo-600 transition group-hover:bg-indigo-100"
        >
          <AppIcon name="agents" :size="18" />
        </div>
        <div>
          <p class="text-sm font-semibold text-slate-900">{{ agent.name }}</p>
          <p class="text-[11px] text-slate-400">v{{ agent.version }}</p>
        </div>
      </div>
      <span class="chip border border-emerald-200 bg-emerald-50 text-emerald-700">
        <span class="h-1.5 w-1.5 rounded-full bg-emerald-500" />
        {{ agent.status }}
      </span>
    </div>

    <p class="mt-3 line-clamp-2 text-xs leading-5 text-slate-500">{{ agent.description }}</p>

    <div class="mt-3 flex flex-wrap gap-1.5">
      <span class="chip bg-slate-100 text-slate-600">{{ modeLabel }}</span>
      <span class="chip bg-slate-100 text-slate-600">{{ agent.default_model_profile }}</span>
      <span class="chip bg-slate-100 text-slate-600">{{ resourceLabel }}</span>
      <span
        class="chip"
        :class="agent.allow_cloud ? 'bg-sky-50 text-sky-700' : 'bg-slate-100 text-slate-500'"
      >
        {{ agent.allow_cloud ? '允许云端降级' : '仅本地' }}
      </span>
    </div>

    <div class="mt-auto flex items-center justify-between border-t border-slate-100 pt-3 text-[11px] text-slate-400">
      <span>{{ durationLabel }}</span>
      <span class="inline-flex items-center gap-1 font-medium text-indigo-600 opacity-0 transition group-hover:opacity-100">
        查看详情
        <AppIcon name="external" :size="12" />
      </span>
    </div>
  </button>
</template>
