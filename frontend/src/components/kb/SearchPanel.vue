<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NInput, NSelect, useMessage } from 'naive-ui'

import { useKnowledgeSearchMutation } from '@/api/queries/documents'
import { describeError } from '@/api/client'
import AppIcon from '@/components/AppIcon.vue'
import type { KnowledgeSearchResponse } from '@/api/types'
import { shortId } from '@/utils/format'

const messageApi = useMessage()
const mutation = useKnowledgeSearchMutation()

const query = ref('')
const topK = ref(3)
const result = ref<KnowledgeSearchResponse | null>(null)
const error = ref('')
const searched = ref(false)

const topKOptions = [1, 2, 3, 4, 5].map((value) => ({ label: `Top ${value}`, value }))

function scoreClass(score: number): string {
  if (score >= 0.7) return 'bg-emerald-500'
  if (score >= 0.5) return 'bg-sky-500'
  return 'bg-amber-500'
}

function scoreTextClass(score: number): string {
  if (score >= 0.7) return 'text-emerald-700'
  if (score >= 0.5) return 'text-sky-700'
  return 'text-amber-700'
}

async function search(): Promise<void> {
  const text = query.value.trim()
  if (!text || mutation.isPending.value) return
  error.value = ''
  try {
    result.value = await mutation.mutateAsync({ query: text, top_k: topK.value })
    searched.value = true
  } catch (err) {
    error.value = describeError(err)
    messageApi.error(describeError(err))
  }
}
</script>

<template>
  <div class="panel p-4">
    <p class="text-xs font-semibold text-slate-700">知识库检索</p>
    <p class="mt-0.5 text-[11px] text-slate-400">向量为主，FTS5 关键词加权合并召回（中文按 bigram 分词）</p>

    <div class="mt-3 flex flex-col gap-2 sm:flex-row">
      <NInput
        v-model:value="query"
        placeholder="输入检索问题，例如：keep_alive 的作用是什么？"
        @keydown.enter.prevent="search"
      />
      <div class="flex items-center gap-2">
        <NSelect v-model:value="topK" :options="topKOptions" class="w-28" />
        <NButton type="primary" :loading="mutation.isPending.value" @click="search">
          <template #icon>
            <AppIcon name="search" :size="14" />
          </template>
          检索
        </NButton>
      </div>
    </div>

    <div
      v-if="error"
      class="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
    >
      {{ error }}
    </div>

    <div v-if="mutation.isPending.value" class="mt-4 space-y-2">
      <div v-for="index in 3" :key="index" class="h-20 animate-pulse rounded-lg border border-slate-200 bg-slate-50" />
    </div>

    <div
      v-else-if="searched && result && !result.items.length"
      class="mt-4 rounded-lg border border-dashed border-slate-300 px-4 py-10 text-center text-xs text-slate-400"
    >
      没有召回结果，试试调整问题或先上传文档
    </div>

    <ul v-else-if="result && result.items.length" class="mt-4 space-y-2">
      <li
        v-for="hit in result.items"
        :key="hit.chunk_id"
        class="rounded-lg border border-slate-200 bg-white p-3"
      >
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2 text-[11px] text-slate-500">
            <span class="font-mono">{{ shortId(hit.chunk_id, 12) }}</span>
            <span class="text-slate-300">·</span>
            <span class="font-mono">doc {{ shortId(hit.document_id, 8) }}</span>
          </div>
          <span class="text-xs font-semibold" :class="scoreTextClass(hit.score)">
            {{ hit.score.toFixed(3) }}
          </span>
        </div>

        <div class="mt-1.5 h-1 w-full rounded-full bg-slate-100">
          <div
            class="h-1 rounded-full transition-all"
            :class="scoreClass(hit.score)"
            :style="{ width: `${Math.min(100, Math.max(0, hit.score * 100))}%` }"
          />
        </div>

        <p class="mt-2 whitespace-pre-wrap break-words text-xs leading-6 text-slate-700">
          {{ hit.text }}
        </p>

        <div class="mt-2 flex items-center justify-between text-[10px] text-slate-400">
          <span>定位：{{ hit.position[0] }} – {{ hit.position[1] }}</span>
          <span v-if="hit.score < 0.5" class="rounded bg-amber-50 px-1.5 py-0.5 text-amber-700">
            低相关
          </span>
        </div>
      </li>
    </ul>

    <div
      v-else-if="!searched"
      class="mt-4 rounded-lg border border-dashed border-slate-300 px-4 py-10 text-center text-xs text-slate-400"
    >
      输入问题后检索，结果会展示相关度与原文定位
    </div>
  </div>
</template>
