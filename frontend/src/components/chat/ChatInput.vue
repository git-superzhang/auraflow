<script setup lang="ts">
import { nextTick, ref } from 'vue'

import AppIcon from '@/components/AppIcon.vue'
import type { SearchMode } from '@/api/types'

const props = defineProps<{ streaming: boolean }>()
const emit = defineEmits<{
  (e: 'send', payload: { content: string; mode: SearchMode }): void
  (e: 'stop'): void
}>()

const text = ref('')
const mode = ref<SearchMode>('auto')
const textarea = ref<HTMLTextAreaElement | null>(null)

const modes: { value: SearchMode; label: string; hint: string }[] = [
  { value: 'auto', label: '自动', hint: '由系统判定是否需要联网' },
  { value: 'none', label: '本地', hint: '强制快路径，不联网' },
  { value: 'force_search', label: '强制联网', hint: '跳过判定，必须搜索' },
]

function resize(): void {
  const el = textarea.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 200)}px`
}

function submit(): void {
  const content = text.value.trim()
  if (!content || props.streaming) return
  emit('send', { content, mode: mode.value })
  text.value = ''
  void nextTick(resize)
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    submit()
  }
}
</script>

<template>
  <div class="rounded-2xl border border-slate-200 bg-white p-3 shadow-card">
    <div class="mb-2 flex flex-wrap items-center gap-1.5">
      <button
        v-for="item in modes"
        :key="item.value"
        type="button"
        class="rounded-full border px-2.5 py-1 text-xs font-medium transition"
        :class="
          mode === item.value
            ? item.value === 'force_search'
              ? 'border-violet-300 bg-violet-50 text-violet-700'
              : 'border-indigo-300 bg-indigo-50 text-indigo-700'
            : 'border-slate-200 bg-white text-slate-500 hover:border-slate-300'
        "
        :title="item.hint"
        @click="mode = item.value"
      >
        {{ item.label }}
      </button>
      <span class="ml-auto hidden text-[11px] text-slate-400 sm:block">
        {{ modes.find((item) => item.value === mode)?.hint }}
      </span>
    </div>

    <textarea
      ref="textarea"
      v-model="text"
      rows="1"
      placeholder="输入问题，Enter 发送，Shift + Enter 换行"
      class="block max-h-52 w-full resize-none border-0 bg-transparent px-1 py-1 text-sm leading-6 text-slate-800 outline-none placeholder:text-slate-400"
      @input="resize"
      @keydown="onKeydown"
    />

    <div class="mt-1 flex items-center justify-between">
      <span class="text-[11px] text-slate-400">
        {{ streaming ? '正在生成回复，可停止接收' : '回答仅基于本地模型与召回片段' }}
      </span>
      <button
        v-if="streaming"
        type="button"
        class="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-rose-700"
        @click="emit('stop')"
      >
        <AppIcon name="stop" :size="13" />
        停止接收
      </button>
      <button
        v-else
        type="button"
        class="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-slate-300"
        :disabled="!text.trim()"
        @click="submit"
      >
        <AppIcon name="send" :size="13" />
        发送
      </button>
    </div>
  </div>
</template>
