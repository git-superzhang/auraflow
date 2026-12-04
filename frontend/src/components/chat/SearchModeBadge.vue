<script setup lang="ts">
import { computed } from 'vue'

import type { ChatPhase } from '@/stores/chat'
import type { ResolvedSearchMode, SearchMode } from '@/api/types'

const props = withDefaults(
  defineProps<{
    phase: ChatPhase
    requested: SearchMode
    resolved?: ResolvedSearchMode | null
    citationCount?: number
    degraded?: boolean
  }>(),
  { resolved: null, citationCount: 0, degraded: false },
)

interface BadgeView {
  label: string
  className: string
  dotClass: string
  pulsing: boolean
}

const view = computed<BadgeView>(() => {
  switch (props.phase) {
    case 'checking':
      return {
        label: '正在联网核对',
        className: 'border-sky-200 bg-sky-50 text-sky-700',
        dotClass: 'bg-sky-500',
        pulsing: true,
      }
    case 'searching':
      return {
        label: '正在搜索',
        className: 'border-sky-200 bg-sky-50 text-sky-700',
        dotClass: 'bg-sky-500',
        pulsing: true,
      }
    case 'answering':
      return {
        label: '生成回答中',
        className: 'border-indigo-200 bg-indigo-50 text-indigo-700',
        dotClass: 'bg-indigo-500',
        pulsing: true,
      }
    case 'answered':
      if (props.degraded) {
        return {
          label: '已降级 · 本地直答',
          className: 'border-amber-200 bg-amber-50 text-amber-700',
          dotClass: 'bg-amber-500',
          pulsing: false,
        }
      }
      if (props.citationCount === 0) {
        return {
          label: '联网无有效引用',
          className: 'border-slate-200 bg-slate-100 text-slate-600',
          dotClass: 'bg-slate-400',
          pulsing: false,
        }
      }
      return {
        label: `已联网 · ${props.citationCount} 个来源`,
        className: 'border-emerald-200 bg-emerald-50 text-emerald-700',
        dotClass: 'bg-emerald-500',
        pulsing: false,
      }
    case 'direct':
      return {
        label: '未联网 · 本地直答',
        className: 'border-slate-200 bg-slate-100 text-slate-600',
        dotClass: 'bg-slate-400',
        pulsing: false,
      }
    default:
      if (props.requested === 'force_search') {
        return {
          label: '强制联网',
          className: 'border-violet-200 bg-violet-50 text-violet-700',
          dotClass: 'bg-violet-500',
          pulsing: false,
        }
      }
      if (props.requested === 'none') {
        return {
          label: '本地直答',
          className: 'border-slate-200 bg-slate-100 text-slate-600',
          dotClass: 'bg-slate-400',
          pulsing: false,
        }
      }
      return {
        label: '自动判定联网',
        className: 'border-slate-200 bg-white text-slate-600',
        dotClass: 'bg-slate-400',
        pulsing: false,
      }
  }
})
</script>

<template>
  <span class="inline-flex flex-wrap items-center gap-1.5">
    <span
      class="chip border"
      :class="view.className"
      data-testid="search-mode-badge"
      :data-phase="phase"
      :data-requested="requested"
    >
      <span class="h-1.5 w-1.5 rounded-full" :class="[view.dotClass, view.pulsing ? 'animate-pulse-soft' : '']" />
      {{ view.label }}
    </span>
    <!-- force_search 单独标识（docs/02-架构/前端架构.md §11.5） -->
    <span
      v-if="requested === 'force_search'"
      class="chip border border-violet-200 bg-violet-50 text-violet-700"
      data-testid="force-search-badge"
    >
      强制联网
    </span>
    <span
      v-else-if="requested === 'none' && phase !== 'direct' && phase !== 'idle'"
      class="chip border border-slate-200 bg-white text-slate-500"
    >
      本地直答
    </span>
  </span>
</template>
