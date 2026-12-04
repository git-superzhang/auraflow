<script setup lang="ts">
import { computed } from 'vue'
import { useMessage } from 'naive-ui'

import AppIcon from '@/components/AppIcon.vue'
import CitationList from '@/components/chat/CitationList.vue'
import SearchModeBadge from '@/components/chat/SearchModeBadge.vue'
import type { ChatMessageItem } from '@/stores/chat'

const props = defineProps<{ message: ChatMessageItem; streaming: boolean }>()
const emit = defineEmits<{ (e: 'retry', id: string): void; (e: 'stop'): void }>()

const messageApi = useMessage()

const isUser = computed(() => props.message.role === 'user')
const showTyping = computed(
  () => !isUser.value && props.streaming && !props.message.content && !props.message.thinking,
)
const placeholderText = computed(() => {
  switch (props.message.phase) {
    case 'checking':
      return '正在联网核对…'
    case 'searching':
      return '正在搜索并筛选资料…'
    case 'answering':
      return '正在生成回答…'
    default:
      return '等待模型响应…'
  }
})

const statusLabel = computed(() => {
  switch (props.message.status) {
    case 'sending':
      return '提交中'
    case 'streaming':
      return '生成中'
    case 'completed':
      return '已完成'
    case 'cancelled':
      return '已停止接收'
    default:
      return '失败'
  }
})

const timeLabel = computed(() =>
  new Date(props.message.createdAt).toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
  }),
)

// 联网降级属于提示性信息（已给出可用回答），与其它告警区分色调
const DEGRADED_CODES = new Set(['evidence_insufficient', 'search_failed'])

function warningTone(code: string): string {
  return DEGRADED_CODES.has(code)
    ? 'border-sky-200 bg-sky-50 text-sky-800'
    : 'border-amber-200 bg-amber-50 text-amber-800'
}

async function copyContent(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.message.content)
    messageApi.success('已复制')
  } catch {
    messageApi.error('复制失败，请手动选择文本')
  }
}
</script>

<template>
  <div class="flex animate-fade-up gap-3" :class="isUser ? 'flex-row-reverse' : ''">
    <div
      v-if="isUser"
      class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-slate-900 text-xs font-semibold text-white"
    >
      我
    </div>
    <div
      v-else
      class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-indigo-500 to-violet-500 text-white"
    >
      <AppIcon name="sparkles" :size="16" />
    </div>

    <div class="min-w-0 max-w-[min(100%,46rem)] flex-1" :class="isUser ? 'flex flex-col items-end' : ''">
      <div
        v-if="isUser"
        class="whitespace-pre-wrap rounded-2xl rounded-tr-sm bg-indigo-600 px-4 py-2.5 text-sm leading-6 text-white shadow-sm"
      >
        {{ message.content }}
      </div>

      <div v-else class="w-full rounded-2xl rounded-tl-sm border border-slate-200 bg-white px-4 py-3 shadow-card">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <SearchModeBadge
            :phase="message.phase"
            :requested="message.requestedMode"
            :resolved="message.resolvedMode"
            :citation-count="message.citations.length"
            :degraded="message.degraded"
          />
          <span
            v-if="message.connection === 'reconnecting'"
            class="chip border border-amber-200 bg-amber-50 text-amber-700"
          >
            <span class="h-1.5 w-1.5 animate-pulse-soft rounded-full bg-amber-500" />
            连接恢复中
          </span>
          <span v-else-if="streaming" class="text-[11px] text-slate-400">SSE 实时</span>
        </div>

        <div v-if="showTyping" class="mt-3 flex items-center gap-2 text-sm text-slate-500">
          <span class="flex items-center gap-1">
            <span class="h-1.5 w-1.5 animate-bounce rounded-full bg-indigo-400 [animation-delay:-0.2s]" />
            <span class="h-1.5 w-1.5 animate-bounce rounded-full bg-indigo-400 [animation-delay:-0.1s]" />
            <span class="h-1.5 w-1.5 animate-bounce rounded-full bg-indigo-400" />
          </span>
          {{ placeholderText }}
        </div>

        <details
          v-if="message.thinking"
          class="mt-3 rounded-lg border border-slate-200 bg-slate-50/80 px-3 py-2"
          :open="streaming && !message.content"
        >
          <summary class="flex cursor-pointer select-none items-center gap-1.5 text-xs font-medium text-slate-500">
            思考过程
            <span v-if="streaming && !message.content" class="text-[11px] font-normal text-indigo-500">
              思考中…
            </span>
          </summary>
          <div
            class="mt-2 max-h-64 overflow-y-auto whitespace-pre-wrap break-words text-xs leading-6 text-slate-500"
          >
            {{ message.thinking }}
          </div>
        </details>

        <p
          v-if="message.content"
          class="mt-3 whitespace-pre-wrap break-words text-sm leading-7 text-slate-800"
        >
          {{ message.content }}<span
            v-if="streaming"
            class="ml-0.5 inline-block h-4 w-1.5 animate-pulse-soft rounded-sm bg-indigo-500 align-middle"
          />
        </p>

        <div v-if="message.steps.length" class="mt-3 flex flex-wrap gap-1.5">
          <span
            v-for="step in message.steps"
            :key="step.name"
            class="chip border"
            :class="
              step.status === 'running'
                ? 'border-sky-200 bg-sky-50 text-sky-700'
                : 'border-slate-200 bg-slate-50 text-slate-500'
            "
          >
            {{ step.name }}
            <span v-if="typeof step.progress === 'number'">{{ Math.round(step.progress * 100) }}%</span>
          </span>
        </div>

        <div
          v-for="warning in message.warnings"
          :key="`${warning.code}-${warning.message}`"
          class="mt-2 flex items-start gap-1.5 rounded-md border px-2.5 py-1.5 text-xs"
          :class="warningTone(warning.code)"
        >
          <AppIcon name="alert" :size="14" class="mt-0.5 shrink-0" />
          <span>{{ warning.message || warning.code }}</span>
        </div>

        <div
          v-if="message.error"
          class="mt-2 flex items-start gap-1.5 rounded-md border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-xs text-rose-700"
        >
          <AppIcon name="alert" :size="14" class="mt-0.5 shrink-0" />
          <span>{{ message.error.message }}</span>
        </div>

        <CitationList :citations="message.citations" />

        <div class="mt-3 flex items-center gap-2 border-t border-slate-100 pt-2">
          <button
            v-if="streaming"
            type="button"
            class="chip border border-slate-200 bg-white text-slate-600 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
            @click="emit('stop')"
          >
            <AppIcon name="stop" :size="12" />
            停止接收
          </button>
          <button
            v-if="message.status === 'failed' || message.status === 'cancelled'"
            type="button"
            class="chip border border-indigo-200 bg-indigo-50 text-indigo-700 transition hover:bg-indigo-100"
            @click="emit('retry', message.id)"
          >
            <AppIcon name="refresh" :size="12" />
            重试
          </button>
          <button
            v-if="message.content"
            type="button"
            class="chip border border-transparent text-slate-400 transition hover:border-slate-200 hover:text-slate-600"
            @click="copyContent"
          >
            复制
          </button>
          <span class="ml-auto text-[11px] text-slate-400">{{ statusLabel }}</span>
        </div>
      </div>

      <div v-if="isUser" class="mt-1 pr-1 text-[11px] text-slate-400">{{ timeLabel }}</div>
    </div>
  </div>
</template>
