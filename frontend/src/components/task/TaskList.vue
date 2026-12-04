<script setup lang="ts">
import AppIcon from '@/components/AppIcon.vue'
import type { TaskSummary } from '@/api/types'
import {
  formatDateTime,
  shortId,
  statusLabel,
  statusTone,
  tierLabel,
  toneClass,
  toneDot,
} from '@/utils/format'

defineProps<{ items: TaskSummary[]; selectedId: string | null; loading?: boolean }>()
defineEmits<{ (e: 'select', id: string): void }>()
</script>

<template>
  <div class="space-y-2">
    <div v-if="loading && !items.length" class="space-y-2">
      <div v-for="index in 5" :key="index" class="h-20 animate-pulse rounded-xl border border-slate-200 bg-white" />
    </div>

    <div v-else-if="!items.length" class="rounded-xl border border-dashed border-slate-300 bg-white px-4 py-12 text-center">
      <AppIcon name="tasks" :size="24" class="mx-auto text-slate-300" />
      <p class="mt-2 text-sm font-medium text-slate-600">暂无任务</p>
      <p class="mt-1 text-xs text-slate-400">文档解析或 Agent 执行后会出现在这里</p>
    </div>

    <button
      v-for="task in items"
      :key="task.task_id"
      type="button"
      class="w-full rounded-xl border bg-white p-3 text-left shadow-sm transition hover:border-indigo-200 hover:shadow"
      :class="selectedId === task.task_id ? 'border-indigo-300 ring-2 ring-indigo-100' : 'border-slate-200'"
      @click="$emit('select', task.task_id)"
    >
      <div class="flex items-center justify-between gap-2">
        <span class="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
          <AppIcon name="agents" :size="14" class="text-slate-400" />
          {{ task.agent_id }}
        </span>
        <span class="chip border" :class="toneClass(statusTone(task.status))">
          <span
            class="h-1.5 w-1.5 rounded-full"
            :class="[toneDot(statusTone(task.status)), task.status === 'running' ? 'animate-pulse-soft' : '']"
          />
          {{ statusLabel(task.status) }}
        </span>
      </div>

      <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500">
        <span>{{ task.type }}</span>
        <span class="text-slate-300">·</span>
        <span>{{ tierLabel(task.tier) }}</span>
        <span class="text-slate-300">·</span>
        <span class="font-mono">{{ shortId(task.task_id) }}</span>
      </div>

      <p class="mt-1 text-[11px] text-slate-400">创建于 {{ formatDateTime(task.created_at) }}</p>
    </button>
  </div>
</template>
