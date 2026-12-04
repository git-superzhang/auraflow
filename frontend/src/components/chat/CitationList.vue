<script setup lang="ts">
import { computed } from 'vue'

import type { Citation } from '@/api/types'

const props = defineProps<{ citations: Citation[] }>()

const items = computed(() => props.citations.filter((item) => item.title || item.url))
const lowCount = computed(() => items.value.filter((item) => item.evidence_level === 'low').length)

function hostOf(url: string): string {
  if (!url) return ''
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}
</script>

<template>
  <div v-if="items.length" class="mt-3 rounded-lg border border-slate-200 bg-white/70 p-3">
    <div class="mb-2 flex items-center justify-between">
      <p class="text-xs font-semibold text-slate-600">来源引用</p>
      <p v-if="lowCount" class="text-[11px] text-amber-600">含 {{ lowCount }} 条低置信来源</p>
    </div>
    <ol class="space-y-2">
      <li
        v-for="citation in items"
        :key="`${citation.index}-${citation.url}`"
        class="flex items-start gap-2 rounded-md border px-2.5 py-2 text-xs transition"
        :class="
          citation.evidence_level === 'low'
            ? 'border-amber-200 bg-amber-50/70'
            : 'border-slate-200 bg-slate-50'
        "
        :data-evidence="citation.evidence_level"
      >
        <span
          class="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[10px] font-semibold"
          :class="
            citation.evidence_level === 'low'
              ? 'bg-amber-200 text-amber-800'
              : 'bg-indigo-100 text-indigo-700'
          "
        >
          {{ citation.index }}
        </span>
        <div class="min-w-0 flex-1">
          <a
            v-if="citation.url"
            :href="citation.url"
            target="_blank"
            rel="noopener noreferrer"
            class="line-clamp-2 font-medium text-slate-800 hover:text-indigo-600 hover:underline"
          >
            {{ citation.title || hostOf(citation.url) }}
          </a>
          <p v-else class="line-clamp-2 font-medium text-slate-800">
            {{ citation.title || '未命名来源' }}
          </p>
          <div class="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
            <span v-if="citation.url">{{ hostOf(citation.url) }}</span>
            <span v-if="citation.published_at">· {{ citation.published_at }}</span>
            <span
              v-if="citation.evidence_level === 'low'"
              class="inline-flex items-center gap-1 rounded bg-amber-100 px-1.5 py-0.5 font-medium text-amber-700"
            >
              低置信来源
            </span>
          </div>
        </div>
      </li>
    </ol>
  </div>
</template>
