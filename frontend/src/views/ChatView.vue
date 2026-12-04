<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NDrawer, NDrawerContent, NPopconfirm, useMessage } from 'naive-ui'

import { describeError } from '@/api/client'
import AppIcon from '@/components/AppIcon.vue'
import ChatInput from '@/components/chat/ChatInput.vue'
import ChatSettingsDrawer from '@/components/chat/ChatSettingsDrawer.vue'
import MessageItem from '@/components/chat/MessageItem.vue'
import SearchModeBadge from '@/components/chat/SearchModeBadge.vue'
import type { SearchMode } from '@/api/types'
import { useChatStore } from '@/stores/chat'

const chat = useChatStore()
const router = useRouter()
const messageApi = useMessage()
const scroller = ref<HTMLElement | null>(null)
const settingsOpen = ref(false)
const historyOpen = ref(false)

const suggestions = [
  { text: '今天上海天气怎么样？', hint: '联网核对' },
  { text: '解释一下 Ollama 的 keep_alive 参数作用', hint: '本地直答' },
  { text: '用三句话总结 AuraFlow 的联网判定流程', hint: '本地直答' },
]

function scrollToBottom(): void {
  void nextTick(() => {
    const el = scroller.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

onMounted(() => {
  chat.resume()
  void chat.loadSessions()
  scrollToBottom()
})

watch(
  () => [
    chat.messages.length,
    chat.lastAssistant?.content,
    chat.lastAssistant?.warnings.length,
    chat.lastAssistant?.phase,
  ],
  () => scrollToBottom(),
)

async function handleSend(payload: { content: string; mode: SearchMode }): Promise<void> {
  await chat.send(payload.content, payload.mode)
}

function handleRetry(id: string): void {
  void chat.retry(id)
}

function handleStop(): void {
  chat.stop()
  messageApi.info('已停止接收本次回复')
}

function newChat(): void {
  if (chat.isStreaming) {
    messageApi.warning('请先停止当前回复再新建对话')
    return
  }
  chat.newSession()
  void chat.loadSessions()
  messageApi.success('已创建新会话')
}

function openHistory(): void {
  historyOpen.value = true
  void chat.loadSessions()
}

async function switchSession(target: string): Promise<void> {
  if (chat.isStreaming) {
    messageApi.warning('请先停止当前回复再切换会话')
    return
  }
  if (target === chat.sessionId) {
    historyOpen.value = false
    return
  }
  try {
    await chat.openSession(target)
    historyOpen.value = false
    scrollToBottom()
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

async function removeSession(target: string): Promise<void> {
  try {
    await chat.deleteSession(target)
    messageApi.success('会话已删除')
  } catch (error) {
    messageApi.error(describeError(error))
  }
}

function formatTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function useSuggestion(text: string): void {
  if (chat.isStreaming) return
  void chat.send(text, 'auto')
}

function openDebug(): void {
  if (!chat.sessionId) {
    messageApi.warning('请先发送一条消息，再查看执行日志')
    return
  }
  void router.push({ name: 'chat-debug', query: { session: chat.sessionId } })
}
</script>

<template>
  <div class="flex h-full flex-col bg-slate-50">
    <div
      class="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3 md:px-8"
    >
      <div class="flex flex-wrap items-center gap-2">
        <span class="chip max-w-[240px] bg-slate-100 text-slate-600">
          <AppIcon name="chat" :size="14" />
          <span class="truncate">{{ chat.sessionId ? chat.sessionTitle : '新会话' }}</span>
        </span>
        <SearchModeBadge
          v-if="chat.lastAssistant"
          :phase="chat.currentPhase"
          :requested="chat.lastAssistant.requestedMode"
          :resolved="chat.lastAssistant.resolvedMode"
          :citation-count="chat.lastAssistant.citations.length"
        />
        <span
          v-if="chat.lastAssistant?.connection === 'reconnecting'"
          class="chip border border-amber-200 bg-amber-50 text-amber-700"
        >
          <span class="h-1.5 w-1.5 animate-pulse-soft rounded-full bg-amber-500" />
          连接中断，正在按 seq 恢复
        </span>
      </div>
      <div class="flex items-center gap-2">
        <NButton size="small" quaternary @click="openHistory">
          <template #icon>
            <AppIcon name="history" :size="14" />
          </template>
          历史
        </NButton>
        <NButton size="small" quaternary @click="openDebug">
          <template #icon>
            <AppIcon name="search" :size="14" />
          </template>
          调试
        </NButton>
        <NButton size="small" quaternary @click="settingsOpen = true">
          <template #icon>
            <AppIcon name="settings" :size="14" />
          </template>
          配置
        </NButton>
        <NButton size="small" secondary @click="newChat">
          <template #icon>
            <AppIcon name="plus" :size="14" />
          </template>
          新对话
        </NButton>
      </div>
    </div>

    <div ref="scroller" class="min-h-0 flex-1 overflow-y-auto">
      <div class="mx-auto flex min-h-full w-full max-w-4xl flex-col px-4 py-6 md:px-8">
        <div
          v-if="!chat.messages.length"
          class="flex flex-1 flex-col items-center justify-center py-10 text-center"
        >
          <div
            class="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-indigo-500 to-violet-500 text-white shadow-lg shadow-indigo-200"
          >
            <AppIcon name="sparkles" :size="26" />
          </div>
          <h2 class="mt-4 text-lg font-semibold text-slate-900">今天想核对什么？</h2>
          <p class="mt-1 max-w-md text-sm text-slate-500">
            默认由系统判定是否联网；也可以手动切换「本地」或「强制联网」。
          </p>
          <div class="mt-6 grid w-full max-w-xl gap-2 sm:grid-cols-1">
            <button
              v-for="item in suggestions"
              :key="item.text"
              type="button"
              class="group flex items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-left text-sm text-slate-700 shadow-sm transition hover:border-indigo-200 hover:bg-indigo-50/40"
              @click="useSuggestion(item.text)"
            >
              <span>{{ item.text }}</span>
              <span class="chip bg-slate-100 text-slate-500 group-hover:bg-white">{{ item.hint }}</span>
            </button>
          </div>
        </div>

        <div v-else class="space-y-6 pb-4">
          <MessageItem
            v-for="item in chat.messages"
            :key="item.id"
            :message="item"
            :streaming="chat.activeMessage?.id === item.id && item.status === 'streaming'"
            @retry="handleRetry"
            @stop="handleStop"
          />
        </div>
      </div>
    </div>

    <div class="shrink-0 border-t border-slate-200 bg-white px-4 py-4 md:px-8">
      <div class="mx-auto w-full max-w-4xl">
        <ChatInput :streaming="chat.isStreaming" @send="handleSend" @stop="handleStop" />
        <p class="mt-2 text-center text-[11px] text-slate-400">
          仅将召回的 Top 2~3 片段送入本地模型 · 事件严格按 seq 顺序渲染
        </p>
      </div>
    </div>

    <ChatSettingsDrawer v-model:show="settingsOpen" />

    <NDrawer v-model:show="historyOpen" :width="340" placement="right">
      <NDrawerContent title="历史会话" closable>
        <div v-if="chat.sessionsLoading" class="py-10 text-center text-sm text-slate-400">
          加载中…
        </div>
        <div v-else-if="chat.sessionsError" class="py-10 text-center text-sm text-rose-600">
          {{ chat.sessionsError }}
        </div>
        <div v-else-if="!chat.sessions.length" class="py-10 text-center text-sm text-slate-400">
          还没有历史会话
        </div>
        <div v-else class="space-y-2">
          <div
            v-for="session in chat.sessions"
            :key="session.id"
            class="flex items-center gap-1 rounded-xl border pr-1 transition"
            :class="
              session.id === chat.sessionId
                ? 'border-indigo-200 bg-indigo-50/60'
                : 'border-slate-200 bg-white hover:border-indigo-200 hover:bg-indigo-50/40'
            "
          >
            <button
              type="button"
              :disabled="chat.switchingSession"
              class="min-w-0 flex-1 px-3 py-2.5 text-left disabled:opacity-60"
              @click="switchSession(session.id)"
            >
              <div class="truncate text-sm font-medium text-slate-800">
                {{ session.title }}
              </div>
              <div class="mt-1 flex items-center justify-between text-[11px] text-slate-400">
                <span>{{ session.message_count }} 条消息</span>
                <span>{{ formatTime(session.updated_at ?? session.created_at) }}</span>
              </div>
            </button>
            <NPopconfirm @positive-click="removeSession(session.id)">
              <template #trigger>
                <NButton size="tiny" quaternary type="error" :disabled="chat.switchingSession">
                  删除
                </NButton>
              </template>
              删除该会话及全部消息、调试记录？
            </NPopconfirm>
          </div>
        </div>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>
