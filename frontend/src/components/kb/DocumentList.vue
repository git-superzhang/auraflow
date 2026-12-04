<script setup lang="ts">
import { NButton, NPopconfirm } from 'naive-ui'

import AppIcon from '@/components/AppIcon.vue'
import type { DocumentSummary } from '@/api/types'
import {
  formatDateTime,
  shortId,
  statusLabel,
  statusTone,
  toneClass,
  toneDot,
} from '@/utils/format'

defineProps<{
  items: DocumentSummary[]
  total: number
  loading: boolean
  offset: number
  limit: number
}>()

defineEmits<{
  (e: 'refresh'): void
  (e: 'prev'): void
  (e: 'next'): void
  (e: 'tag', tag: string): void
  (e: 'delete', documentId: string): void
}>()
</script>

<template>
  <div class="panel flex min-h-[320px] flex-col p-4">
    <div class="mb-3 flex items-center justify-between">
      <div>
        <p class="text-xs font-semibold text-slate-700">文档列表</p>
        <p class="mt-0.5 text-[11px] text-slate-400">共 {{ total }} 份 · 解析完成前每 3s 自动刷新</p>
      </div>
      <NButton size="tiny" quaternary :loading="loading" @click="$emit('refresh')">
        <template #icon>
          <AppIcon name="refresh" :size="13" />
        </template>
        刷新
      </NButton>
    </div>

    <div v-if="loading && !items.length" class="space-y-2">
      <div v-for="index in 4" :key="index" class="h-16 animate-pulse rounded-lg border border-slate-200 bg-slate-50" />
    </div>

    <div
      v-else-if="!items.length"
      class="flex flex-1 flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 py-10 text-center"
    >
      <AppIcon name="knowledge" :size="24" class="text-slate-300" />
      <p class="mt-2 text-sm font-medium text-slate-600">还没有文档</p>
      <p class="mt-1 text-xs text-slate-400">上传 Markdown / TXT / PDF 后自动解析与分块</p>
    </div>

    <ul v-else class="flex-1 space-y-2">
      <li
        v-for="doc in items"
        :key="doc.document_id"
        class="rounded-lg border border-slate-200 bg-white px-3 py-2.5"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex min-w-0 items-center gap-2">
            <span class="flex h-7 w-7 items-center justify-center rounded-md bg-slate-100 text-slate-500">
              <AppIcon name="knowledge" :size="14" />
            </span>
            <div class="min-w-0">
              <p class="truncate text-xs font-medium text-slate-800">{{ doc.filename }}</p>
              <p class="font-mono text-[10px] text-slate-400">
                {{ doc.kind }} · {{ shortId(doc.document_id, 12) }}
              </p>
            </div>
          </div>
          <span class="chip border" :class="toneClass(statusTone(doc.status))">
            <span
              class="h-1.5 w-1.5 rounded-full"
              :class="[toneDot(statusTone(doc.status)), doc.status === 'parsing' ? 'animate-pulse-soft' : '']"
            />
            {{ statusLabel(doc.status) }}
          </span>
          <NPopconfirm @positive-click="$emit('delete', doc.document_id)">
            <template #trigger>
              <NButton size="tiny" quaternary type="error">删除</NButton>
            </template>
            删除该文档及其分块索引？
          </NPopconfirm>
        </div>

        <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500">
          <span>{{ doc.chunk_count }} 个分块</span>
          <span class="text-slate-300">·</span>
          <span>{{ formatDateTime(doc.created_at) }}</span>
          <span v-if="doc.tags.length" class="flex flex-wrap gap-1">
            <button
              v-for="tag in doc.tags"
              :key="tag"
              type="button"
              class="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-600 hover:bg-indigo-100"
              @click="$emit('tag', tag)"
            >
              #{{ tag }}
            </button>
          </span>
        </div>
      </li>
    </ul>

    <div v-if="total > limit" class="mt-3 flex items-center justify-between">
      <NButton size="tiny" secondary :disabled="offset === 0" @click="$emit('prev')">上一页</NButton>
      <span class="text-[11px] text-slate-400">
        {{ Math.floor(offset / limit) + 1 }} / {{ Math.max(1, Math.ceil(total / limit)) }} 页
      </span>
      <NButton size="tiny" secondary :disabled="offset + limit >= total" @click="$emit('next')">
        下一页
      </NButton>
    </div>
  </div>
</template>
