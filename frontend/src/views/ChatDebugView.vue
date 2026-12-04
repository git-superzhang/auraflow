<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NSpin, useMessage } from 'naive-ui'

import AppIcon from '@/components/AppIcon.vue'
import { apiGet, describeError } from '@/api/client'
import { useChatStore } from '@/stores/chat'

interface DebugEvent {
  seq: number
  ts: string
  event: string
  payload: Record<string, unknown>
}

interface DebugMessage {
  id: string
  role: string
  content: string
  status: string
  model: string | null
  search_mode: string
  created_at: string
  prompt_tokens: number
  completion_tokens: number
  citations: unknown[]
}

interface DebugEntry {
  message: DebugMessage
  events: DebugEvent[]
}

interface DebugResponse {
  session: { id: string; title: string; created_at: string; updated_at: string }
  entries: DebugEntry[]
}

type LineKind = 'delta' | 'debug' | 'tool' | 'warning' | 'error' | 'done' | 'input' | 'other'

interface LineBadge {
  text: string
  className: string
}

interface LogLine {
  seq: number
  time: string
  kind: LineKind
  title: string
  detail?: string
  badges?: LineBadge[]
}

const SOURCE_LABELS: Record<string, LineBadge> = {
  rule: { text: '规则', className: 'bg-amber-100 text-amber-700' },
  model: { text: '模型', className: 'bg-indigo-100 text-indigo-700' },
  forced: { text: '强制', className: 'bg-rose-100 text-rose-700' },
  fallback: { text: '降级', className: 'bg-orange-100 text-orange-700' },
  mode: { text: '手动', className: 'bg-slate-100 text-slate-600' },
}

function sourceBadge(source: string): LineBadge {
  return SOURCE_LABELS[source] ?? { text: source, className: 'bg-slate-100 text-slate-600' }
}

const route = useRoute()
const router = useRouter()
const chat = useChatStore()
const messageApi = useMessage()

const sessionId = computed(() => String(route.query.session ?? chat.sessionId ?? ''))
const loading = ref(false)
const error = ref('')
const data = ref<DebugResponse | null>(null)

function clock(ts: string): string {
  return ts.length >= 23 ? ts.slice(11, 23) : ts
}

/** 把原始事件整理成可读日志行：连续 delta 合并为一段输出。 */
function buildLines(events: DebugEvent[]): LogLine[] {
  const lines: LogLine[] = []
  let buffer = ''
  let bufferHead: DebugEvent | null = null
  let thinkBuffer = ''
  let thinkHead: DebugEvent | null = null

  const flush = (): void => {
    if (bufferHead && buffer) {
      lines.push({
        seq: bufferHead.seq,
        time: clock(bufferHead.ts),
        kind: 'delta',
        title: '模型输出',
        detail: buffer,
      })
    }
    buffer = ''
    bufferHead = null
  }

  const flushThinking = (): void => {
    if (thinkHead && thinkBuffer) {
      lines.push({
        seq: thinkHead.seq,
        time: clock(thinkHead.ts),
        kind: 'debug',
        title: '思考过程',
        detail: thinkBuffer,
      })
    }
    thinkBuffer = ''
    thinkHead = null
  }

  const flushAll = (): void => {
    flush()
    flushThinking()
  }

  for (const event of events) {
    if (event.event === 'thinking_delta') {
      flush()
      thinkHead = thinkHead ?? event
      thinkBuffer += String(event.payload.delta ?? '')
      continue
    }
    if (event.event === 'message_delta') {
      flushThinking()
      bufferHead = bufferHead ?? event
      buffer += String(event.payload.delta ?? '')
      continue
    }
    flushAll()

    if (event.event === 'debug') {
      const payload: Record<string, unknown> = { ...event.payload }
      const stage = String(payload.stage ?? 'debug')
      const message = String(payload.message ?? '')
      const source = String(payload.source ?? '')
      delete payload.stage
      delete payload.message
      delete payload.source
      delete payload.seq
      lines.push({
        seq: event.seq,
        time: clock(event.ts),
        kind: 'debug',
        title: `[${stage}] ${message}`,
        detail: Object.keys(payload).length ? JSON.stringify(payload) : undefined,
        badges: source ? [sourceBadge(source)] : undefined,
      })
    } else if (event.event === 'tool_called') {
      lines.push({
        seq: event.seq,
        time: clock(event.ts),
        kind: 'tool',
        title: `调用工具 ${String(event.payload.tool ?? '')}`,
        detail: JSON.stringify(event.payload.args ?? {}),
      })
    } else if (event.event === 'warning') {
      lines.push({
        seq: event.seq,
        time: clock(event.ts),
        kind: 'warning',
        title: `警告 · ${String(event.payload.code ?? '')}`,
        detail: String(event.payload.message ?? ''),
      })
    } else if (event.event === 'error') {
      lines.push({
        seq: event.seq,
        time: clock(event.ts),
        kind: 'error',
        title: `错误 · ${String(event.payload.code ?? '')}`,
        detail: String(event.payload.message ?? ''),
      })
    } else if (event.event === 'user_input') {
      lines.push({
        seq: event.seq,
        time: clock(event.ts),
        kind: 'input',
        title: '用户输入',
        detail: String(event.payload.content ?? ''),
      })
    } else if (event.event === 'run_completed') {
      const result = (event.payload.result ?? {}) as Record<string, unknown>
      const citations = Array.isArray(event.payload.citations) ? event.payload.citations.length : 0
      lines.push({
        seq: event.seq,
        time: clock(event.ts),
        kind: 'done',
        title: `完成 · search_mode=${String(event.payload.search_mode ?? '-')} · 引用 ${citations} 条`,
        detail: String(result.text ?? ''),
      })
    } else {
      lines.push({
        seq: event.seq,
        time: clock(event.ts),
        kind: 'other',
        title: event.event,
        detail: JSON.stringify(event.payload),
      })
    }
  }
  flushAll()
  return lines
}

const groups = computed(() =>
  (data.value?.entries ?? []).map((entry) => ({ entry, lines: buildLines(entry.events) })),
)

function asText(): string {
  if (!data.value) return ''
  const out: string[] = [`会话：${data.value.session.title}（${data.value.session.id}）`, '']
  for (const group of groups.value) {
    const meta = group.entry.message
    out.push(
      `===== ${meta.role} · ${meta.status} · ${meta.model ?? '-'} · ${clock(meta.created_at)} =====`,
    )
    for (const line of group.lines) {
      out.push(`${line.time} ${line.title}`)
      if (line.detail) out.push(`    ${line.detail}`)
    }
    out.push('')
  }
  return out.join('\n')
}

async function load(): Promise<void> {
  if (!sessionId.value) {
    data.value = null
    return
  }
  loading.value = true
  error.value = ''
  try {
    data.value = await apiGet<DebugResponse>(`/chat/sessions/${sessionId.value}/debug`)
  } catch (err) {
    error.value = describeError(err)
    data.value = null
  } finally {
    loading.value = false
  }
}

async function copyAll(): Promise<void> {
  try {
    await navigator.clipboard.writeText(asText())
    messageApi.success('已复制执行日志')
  } catch {
    messageApi.error('复制失败，请手动选择文本')
  }
}

function backToChat(): void {
  void router.push({ name: 'chat' })
}

const kindClass: Record<LineKind, string> = {
  delta: 'text-slate-600',
  debug: 'text-slate-800',
  tool: 'text-indigo-700',
  warning: 'text-amber-700',
  error: 'text-rose-700',
  done: 'text-emerald-700',
  input: 'text-sky-700',
  other: 'text-slate-500',
}

onMounted(load)
watch(sessionId, load)
</script>

<template>
  <div class="flex h-full flex-col bg-slate-50">
    <div
      class="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-3 md:px-8"
    >
      <div class="flex flex-wrap items-center gap-2">
        <span class="chip bg-slate-100 text-slate-600">
          <AppIcon name="chat" :size="14" />
          {{ data?.session.title ?? '调试日志' }}
        </span>
        <span v-if="data" class="chip bg-slate-100 text-slate-500">
          {{ data.entries.length }} 条消息
        </span>
      </div>
      <div class="flex items-center gap-2">
        <NButton size="small" quaternary :loading="loading" @click="load">刷新</NButton>
        <NButton size="small" quaternary :disabled="!data" @click="copyAll">复制日志</NButton>
        <NButton size="small" secondary @click="backToChat">返回对话</NButton>
      </div>
    </div>

    <div class="min-h-0 flex-1 overflow-y-auto">
      <div class="mx-auto w-full max-w-5xl px-4 py-5 md:px-8">
        <div v-if="!sessionId" class="rounded-xl border border-slate-200 bg-white px-4 py-10 text-center">
          <p class="text-sm text-slate-600">当前还没有会话</p>
          <p class="mt-1 text-xs text-slate-400">先到「通用对话」发送一条消息，再回来查看执行日志</p>
          <NButton class="mt-4" size="small" secondary @click="backToChat">去对话</NButton>
        </div>

        <div v-else-if="loading" class="flex items-center justify-center py-16">
          <NSpin size="small" />
        </div>

        <div
          v-else-if="error"
          class="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
        >
          {{ error }}
        </div>

        <div v-else-if="data && !groups.length" class="py-16 text-center text-sm text-slate-400">
          该会话暂无可展示的执行事件
        </div>

        <div v-else class="space-y-4">
          <section
            v-for="group in groups"
            :key="group.entry.message.id"
            class="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm"
          >
            <header class="flex flex-wrap items-center gap-2 border-b border-slate-100 px-4 py-2.5">
              <span
                class="chip"
                :class="
                  group.entry.message.role === 'user'
                    ? 'bg-sky-50 text-sky-700'
                    : 'bg-indigo-50 text-indigo-700'
                "
              >
                {{ group.entry.message.role === 'user' ? '用户' : '助手' }}
              </span>
              <span class="chip bg-slate-100 text-slate-500">{{ group.entry.message.status }}</span>
              <span v-if="group.entry.message.model" class="chip bg-slate-100 text-slate-500">
                {{ group.entry.message.model }}
              </span>
              <span class="chip bg-slate-100 text-slate-500">
                {{ group.entry.message.search_mode }}
              </span>
              <span class="ml-auto font-mono text-[11px] text-slate-400">
                {{ clock(group.entry.message.created_at) }} ·
                {{ group.entry.events.length }} 事件
              </span>
            </header>

            <div v-if="!group.lines.length" class="px-4 py-3 text-xs text-slate-400">无执行事件</div>

            <ul v-else class="divide-y divide-slate-50">
              <li v-for="line in group.lines" :key="line.seq" class="px-4 py-2">
                <div class="flex gap-3">
                  <span class="w-20 shrink-0 font-mono text-[11px] leading-5 text-slate-400">
                    {{ line.time }}
                  </span>
                  <div class="min-w-0 flex-1">
                    <p
                      class="flex flex-wrap items-center gap-1.5 text-xs font-medium leading-5"
                      :class="kindClass[line.kind]"
                    >
                      <span
                        v-for="badge in line.badges"
                        :key="badge.text"
                        class="rounded px-1.5 py-0.5 text-[10px] font-semibold"
                        :class="badge.className"
                        >{{ badge.text }}</span
                      >
                      <span>{{ line.title }}</span>
                    </p>
                    <pre
                      v-if="line.detail"
                      class="mt-1 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-slate-50 px-2.5 py-1.5 font-mono text-[11px] leading-5 text-slate-600"
                      >{{ line.detail }}</pre
                    >                  </div>
                </div>
              </li>
            </ul>
          </section>
        </div>
      </div>
    </div>
  </div>
</template>
