<script setup lang="ts">
import { computed } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import type { TimelineStep } from '@/components/task/types'
import { formatDuration, statusLabel, toneClass, toneDot, type Tone } from '@/utils/format'

const props = defineProps<{ steps: TimelineStep[] }>()

function toneOf(status: string): Tone {
  switch (status) {
    case 'succeeded':
    case 'completed':
      return 'emerald'
    case 'running':
      return 'sky'
    case 'failed':
      return 'rose'
    case 'cancelled':
      return 'amber'
    default:
      return 'slate'
  }
}

const ordered = computed(() => [...props.steps].sort((a, b) => a.order - b.order))
</script>

<template>
  <div v-if="!ordered.length" class="rounded-lg border border-dashed border-slate-300 px-3 py-4 text-xs text-slate-400">
    暂无步骤记录
  </div>
  <ol v-else class="relative space-y-3 border-l border-slate-200 pl-5">
    <li v-for="step in ordered" :key="`${step.order}-${step.name}`" class="relative">
      <span
        class="absolute -left-[1.6rem] top-0.5 flex h-4 w-4 items-center justify-center rounded-full border bg-white"
        :class="toneClass(toneOf(step.status))"
      >
        <AppIcon v-if="step.status === 'succeeded' || step.status === 'completed'" name="check" :size="10" />
        <span
          v-else-if="step.status === 'running'"
          class="h-2 w-2 animate-spin rounded-full border border-sky-500 border-t-transparent"
        />
        <span v-else class="h-1.5 w-1.5 rounded-full" :class="toneDot(toneOf(step.status))" />
      </span>

      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs font-medium text-slate-700">{{ step.name }}</span>
        <span class="text-[11px] text-slate-400">
          {{ statusLabel(step.status) }} · {{ formatDuration(step.durationMs) }}
        </span>
      </div>

      <div v-if="typeof step.progress === 'number'" class="mt-1.5 h-1 w-full rounded-full bg-slate-100">
        <div
          class="h-1 rounded-full bg-sky-500 transition-all"
          :style="{ width: `${Math.min(100, Math.max(0, step.progress * 100))}%` }"
        />
      </div>
    </li>
  </ol>
</template>
