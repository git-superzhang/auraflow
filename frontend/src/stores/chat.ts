/**
 * 对话 store（docs/02-架构/前端架构.md §6）：
 * - 提交 + 订阅分离：POST 拿 message_id，再订阅 SSE
 * - 联网交互状态机：checking / searching / answering / answered / direct
 * - 事件严格按 seq 顺序消费（SseClient 负责去重），本地持久化以便刷新后续订
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { apiDelete, apiGet, apiPath, apiPost, describeError, newIdempotencyKey } from '@/api/client'
import { SseClient, type SseStatus } from '@/api/sse'
import type {
  ChatMessageDetail,
  ChatMessageResponse,
  ChatSessionSummary,
  Citation,
  ResolvedSearchMode,
  SearchMode,
  SsePayload,
} from '@/api/types'

import { useAuthStore } from './auth'

/** 后端联网占位文案（docs/04-接口/API.md §9.2），仅用于识别，不写入正文。 */
const PLACEHOLDER = '正在联网核对…'
const STORAGE_KEY = 'auraflow.chat.v1'
const TITLE_MAX_CHARS = 24

export type ChatPhase = 'idle' | 'checking' | 'searching' | 'answering' | 'answered' | 'direct'
export type MessageStatus = 'sending' | 'streaming' | 'completed' | 'failed' | 'cancelled'

export interface ChatWarning {
  code: string
  message: string
}

export interface ChatStep {
  name: string
  order: number
  status: 'running' | 'done'
  progress?: number
}

export interface ChatArtifact {
  artifactId: string
  kind: string
}

export interface ChatMessageItem {
  id: string
  role: 'user' | 'assistant'
  content: string
  /** 思考型模型的推理过程（实时增量，不进入正文） */
  thinking: string
  status: MessageStatus
  requestedMode: SearchMode
  resolvedMode: ResolvedSearchMode | null
  phase: ChatPhase
  /** 联网失败/证据不足后回落本地直答（无引用），仅提示用途 */
  degraded: boolean
  citations: Citation[]
  warnings: ChatWarning[]
  steps: ChatStep[]
  artifacts: ChatArtifact[]
  error: { code: string; message: string } | null
  connection: SseStatus | 'idle'
  lastSeq: number
  createdAt: number
}

interface PersistedChat {
  sessionId: string | null
  sessionTitle: string
  messages: ChatMessageItem[]
}

function readStorage(): PersistedChat | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<PersistedChat>
    if (!Array.isArray(parsed.messages)) return null
    return {
      sessionId: typeof parsed.sessionId === 'string' ? parsed.sessionId : null,
      sessionTitle: typeof parsed.sessionTitle === 'string' ? parsed.sessionTitle : '新对话',
      messages: (parsed.messages as ChatMessageItem[]).map((message) => ({
        ...message,
        thinking: typeof message.thinking === 'string' ? message.thinking : '',
        degraded: message.degraded === true,
      })),
    }
  } catch {
    return null
  }
}

function normalizeCitations(value: unknown): Citation[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map<Citation>((item) => ({
      index: Number(item.index) || 0,
      title: typeof item.title === 'string' ? item.title : '',
      url: typeof item.url === 'string' ? item.url : '',
      source_id: Number(item.source_id) || 0,
      published_at: typeof item.published_at === 'string' ? item.published_at : null,
      evidence_level: item.evidence_level === 'low' ? 'low' : 'high',
    }))
    .filter((item) => item.title || item.url)
}

export const useChatStore = defineStore('chat', () => {
  const stored = readStorage()
  const sessionId = ref<string | null>(stored?.sessionId ?? null)
  const sessionTitle = ref<string>(stored?.sessionTitle ?? '新对话')
  const messages = ref<ChatMessageItem[]>(stored?.messages ?? [])
  const activeMessageId = ref<string | null>(null)
  const lastEventAt = ref<number>(0)
  const sessions = ref<ChatSessionSummary[]>([])
  const sessionsLoading = ref(false)
  const sessionsError = ref('')
  const switchingSession = ref(false)

  let client: SseClient | null = null
  let creatingSession: Promise<string> | null = null
  let persistTimer: ReturnType<typeof setTimeout> | null = null
  let resumed = false

  const lastAssistant = computed<ChatMessageItem | null>(() => {
    for (let i = messages.value.length - 1; i >= 0; i -= 1) {
      if (messages.value[i].role === 'assistant') return messages.value[i]
    }
    return null
  })

  const currentPhase = computed<ChatPhase>(() => lastAssistant.value?.phase ?? 'idle')

  const isStreaming = computed<boolean>(() => {
    const message = activeMessageId.value
      ? messages.value.find((item) => item.id === activeMessageId.value)
      : null
    return message?.status === 'streaming'
  })

  const activeMessage = computed<ChatMessageItem | null>(() =>
    activeMessageId.value
      ? messages.value.find((item) => item.id === activeMessageId.value) ?? null
      : null,
  )

  function persist(): void {
    if (persistTimer) {
      clearTimeout(persistTimer)
      persistTimer = null
    }
    try {
      const payload: PersistedChat = {
        sessionId: sessionId.value,
        sessionTitle: sessionTitle.value,
        messages: messages.value.slice(-60),
      }
      localStorage.setItem(STORAGE_KEY, JSON.stringify(payload))
    } catch {
      // 持久化失败不影响主流程
    }
  }

  function schedulePersist(): void {
    if (persistTimer) return
    persistTimer = setTimeout(() => {
      persistTimer = null
      persist()
    }, 250)
  }

  function ensureSession(): Promise<string> {
    if (sessionId.value) return Promise.resolve(sessionId.value)
    if (!creatingSession) {
      creatingSession = apiPost<ChatSessionSummary>('/chat/sessions', {
        title: sessionTitle.value,
      })
        .then((session) => {
          sessionId.value = session.id
          persist()
          return session.id
        })
        .finally(() => {
          creatingSession = null
        })
    }
    return creatingSession
  }

  function autoTitle(content: string): string {
    const text = content.replace(/\s+/g, ' ').trim()
    if (!text) return '新对话'
    return text.length <= TITLE_MAX_CHARS ? text : `${text.slice(0, TITLE_MAX_CHARS)}…`
  }

  async function loadSessions(): Promise<void> {
    sessionsLoading.value = true
    try {
      sessions.value = await apiGet<ChatSessionSummary[]>('/chat/sessions', { limit: 50 })
      sessionsError.value = ''
    } catch (error) {
      sessionsError.value = describeError(error)
    } finally {
      sessionsLoading.value = false
    }
  }

  function historyItem(row: ChatMessageDetail, requestedMode: SearchMode): ChatMessageItem {
    const status = row.status as MessageStatus
    const resolvedMode: ResolvedSearchMode | null =
      row.role === 'assistant' && status === 'completed'
        ? row.search_mode === 'searched'
          ? 'searched'
          : 'none'
        : null
    const phase: ChatPhase =
      resolvedMode === null ? 'idle' : resolvedMode === 'searched' ? 'answered' : 'direct'
    return {
      id: row.id,
      role: row.role,
      content: row.content,
      thinking: '',
      status,
      requestedMode,
      resolvedMode,
      phase,
      // 历史消息只存 search_mode，无法还原降级标记；0 引用时由徽标显示「联网无有效引用」
      degraded: false,
      citations: row.citations ?? [],
      warnings: [],
      steps: [],
      artifacts: [],
      error: status === 'failed' ? { code: 'run_failed', message: '生成回复失败' } : null,
      connection: 'idle',
      lastSeq: 0,
      createdAt: Date.parse(row.created_at) || Date.now(),
    }
  }

  /** 切换到历史会话：拉取消息；若存在进行中的回复则按 seq 续订。 */
  async function openSession(target: string): Promise<void> {
    if (target === sessionId.value) return
    detach()
    switchingSession.value = true
    try {
      const rows = await apiGet<ChatMessageDetail[]>(`/chat/sessions/${target}/messages`)
      let requestedMode: SearchMode = 'auto'
      const items = rows.map((row) => {
        if (row.role === 'user') requestedMode = row.search_mode as SearchMode
        return historyItem(row, row.role === 'user' ? (row.search_mode as SearchMode) : requestedMode)
      })
      messages.value = items
      sessionId.value = target
      sessionTitle.value = sessions.value.find((item) => item.id === target)?.title ?? '历史会话'
      persist()

      const pending = [...items]
        .reverse()
        .find((item) => item.role === 'assistant' && item.status === 'streaming')
      if (pending) attach(pending, 0)
    } finally {
      switchingSession.value = false
    }
  }

  /** 删除会话；若删除的是当前会话则回到新会话状态。 */
  async function deleteSession(target: string): Promise<void> {
    await apiDelete(`/chat/sessions/${target}`)
    sessions.value = sessions.value.filter((item) => item.id !== target)
    if (target !== sessionId.value) return
    detach()
    sessionId.value = null
    sessionTitle.value = '新对话'
    messages.value = []
    persist()
  }

  function createAssistant(mode: SearchMode): ChatMessageItem {
    return {
      id: `pending-${newIdempotencyKey()}`,
      role: 'assistant',
      content: '',
      thinking: '',
      status: 'sending',
      requestedMode: mode,
      resolvedMode: null,
      phase: 'idle',
      degraded: false,
      citations: [],
      warnings: [],
      steps: [],
      artifacts: [],
      error: null,
      connection: 'idle',
      lastSeq: 0,
      createdAt: Date.now(),
    }
  }

  function detach(): void {
    if (client) {
      client.close()
      client = null
    }
    activeMessageId.value = null
  }

  function setStep(message: ChatMessageItem, payload: SsePayload, running: boolean): void {
    const name = String(payload.step_name ?? '')
    if (!name) return
    const existing = message.steps.find((step) => step.name === name)
    if (existing) {
      existing.status = running ? 'running' : 'done'
      if (typeof payload.progress === 'number') existing.progress = payload.progress
      return
    }
    message.steps.push({
      name,
      order: Number(payload.order) || message.steps.length + 1,
      status: running ? 'running' : 'done',
      progress: typeof payload.progress === 'number' ? payload.progress : undefined,
    })
  }

  function applyEvent(message: ChatMessageItem, event: string, payload: SsePayload): void {
    message.lastSeq = payload.seq
    lastEventAt.value = Date.now()

    switch (event) {
      case 'thinking_delta': {
        const thinking = String(payload.delta ?? '')
        if (!thinking) break
        message.thinking += thinking
        message.phase = 'answering'
        break
      }
      case 'message_delta': {
        const delta = String(payload.delta ?? '')
        if (!delta) break
        if (delta === PLACEHOLDER) {
          message.phase = 'checking'
          break
        }
        message.phase = 'answering'
        message.content += delta
        break
      }
      case 'tool_called': {
        if (payload.tool === 'search') {
          message.phase = 'searching'
        }
        break
      }
      case 'run_started': {
        message.steps = []
        break
      }
      case 'step_started': {
        setStep(message, payload, true)
        break
      }
      case 'step_progress': {
        setStep(message, payload, true)
        break
      }
      case 'artifact_created': {
        if (payload.artifact_id) {
          message.artifacts.push({
            artifactId: String(payload.artifact_id),
            kind: String(payload.kind ?? 'file'),
          })
        }
        break
      }
      case 'warning': {
        const warning = {
          code: String(payload.code ?? 'warning'),
          message: String(payload.message ?? ''),
        }
        const duplicated = message.warnings.some(
          (item) => item.code === warning.code && item.message === warning.message,
        )
        if (!duplicated) message.warnings.push(warning)
        break
      }
      case 'error': {
        // 只标记 phase / error，status 交给 onStatus('closed') 统一收尾。
        // 这样 SseClient 完全收尾后 Vue 才更新，避免批量更新打乱 MessageItem 依赖追踪。
        message.phase = 'idle'
        message.connection = 'closed'
        message.error = {
          code: String(payload.code ?? 'internal_error'),
          message: String(payload.message ?? '生成回复失败'),
        }
        break
      }
      case 'run_completed': {
        const result = payload.result
        if (result && typeof result.text === 'string' && !message.content) {
          message.content = result.text
        }
        message.citations = normalizeCitations(payload.citations)
        message.connection = 'closed'

        if (payload.status === 'cancelled') {
          message.status = 'cancelled'
          message.phase = 'idle'
        } else if (payload.status === 'failed') {
          message.status = 'failed'
          message.phase = 'idle'
          message.error = { code: 'run_failed', message: '生成回复失败' }
        } else {
          message.resolvedMode = payload.search_mode === 'searched' ? 'searched' : 'none'
          message.degraded = payload.degraded === true
          message.phase = message.resolvedMode === 'searched' ? 'answered' : 'direct'
          message.steps = message.steps.map((step) => ({ ...step, status: 'done' }))
          // 成功完成：不在这里设 status，等 onStatus('closed') 统一设。
          // 这样能和 detach() 一起，在 SseClient 完全收尾后再更新。
        }
        break
      }
      default:
        break
    }

    if (event === 'run_completed' || event === 'error') {
      persist()
    } else {
      schedulePersist()
    }
  }

  function attach(message: ChatMessageItem, initialSeq = 0): void {
    detach()
    if (!message.id || message.id.startsWith('pending-')) return

    // 关键：用 reactive 数组里的 proxy 对象，而不是闭包参数里的原始 plain object。
    // messages.value.push(assistant) 后 Vue 自动把元素包成 reactive proxy，
    // 但 attach 的参数 message 还是 plain object 引用。对 plain object 做属性赋值
    // 不会触发 Vue 响应式更新，必须用 reactive proxy 才能正确通知 MessageItem 重渲染。
    const realMessage =
      messages.value.find((m) => m.id === message.id) ?? message

    const auth = useAuthStore()
    activeMessageId.value = realMessage.id
    client = new SseClient({
      url: apiPath(`/chat/messages/${realMessage.id}/events`),
      getToken: () => auth.accessToken,
      initialSeq,
      terminalEvents: ['run_completed', 'error'],
      onEvent: (event, payload) =>
        applyEvent(realMessage, event, payload as unknown as SsePayload),
      onStatus: (status: SseStatus) => {
        realMessage.connection = status
        if (status === 'failed' && realMessage.status === 'streaming') {
          realMessage.status = 'failed'
          realMessage.phase = 'idle'
          realMessage.error = { code: 'stream_failed', message: '事件流重连失败，可点击重试' }
        } else if (status === 'closed' && realMessage.status === 'streaming') {
          // terminal 事件已处理过 phase / content / citations，
          // 这里补全 status='completed' 并清连接，让 Vue 统一在 SseClient 收尾后渲染。
          realMessage.status = 'completed'
        }
        // 任何 terminal / close 状态都清 activeMessageId，解除 streaming 依赖
        if (status === 'closed' || status === 'failed') {
          activeMessageId.value = null
          client = null
        }
        persist()
      },
      onUnauthorized: () => useAuthStore().refreshAccess(),
    })
    client.start()
  }

  async function submit(
    content: string,
    mode: SearchMode,
    options: { pushUser: boolean },
  ): Promise<void> {
    const text = content.trim()
    if (!text) return

    detach()
    const firstUserMessage = !messages.value.some((item) => item.role === 'user')
    if (options.pushUser) {
      messages.value.push({
        id: `user-${newIdempotencyKey()}`,
        role: 'user',
        content: text,
        thinking: '',
        status: 'completed',
        requestedMode: mode,
        resolvedMode: null,
        phase: 'idle',
        degraded: false,
        citations: [],
        warnings: [],
        steps: [],
        artifacts: [],
        error: null,
        connection: 'idle',
        lastSeq: 0,
        createdAt: Date.now(),
      })
    }
    const assistant = createAssistant(mode)
    messages.value.push(assistant)
    persist()

    try {
      const sid = await ensureSession()
      const response = await apiPost<ChatMessageResponse>(
        `/chat/sessions/${sid}/messages`,
        { content: text, search_mode: mode },
        { idempotencyKey: newIdempotencyKey() },
      )
      assistant.id = response.message_id
      assistant.status = 'streaming'
      if (firstUserMessage) {
        sessionTitle.value = autoTitle(text)
      }
      // 初始 phase 按请求模式推断：force_search 一定联网；none 一定不联网；
      // auto 等后端实际事件（PLACEHOLDER / tool_called）来推进，不预设 checking。
      assistant.phase =
        mode === 'force_search' ? 'checking' : mode === 'none' ? 'direct' : 'idle'
      assistant.connection = 'connecting'
      persist()
      attach(assistant, 0)
    } catch (error) {
      assistant.status = 'failed'
      assistant.phase = 'idle'
      assistant.error = {
        code: error instanceof Error && 'code' in error ? String(error.code) : 'submit_failed',
        message: describeError(error),
      }
      persist()
    }
  }

  function send(content: string, mode: SearchMode): Promise<void> {
    return submit(content, mode, { pushUser: true })
  }

  /** 停止接收事件流（后端任务继续执行，重新进入仍可按 seq 回放）。 */
  function stop(): void {
    const message = activeMessage.value
    if (message && message.status === 'streaming') {
      message.status = 'cancelled'
      message.phase = 'idle'
      message.connection = 'closed'
    }
    detach()
    persist()
  }

  /** 重试：移除失败的助手消息，以相同内容与模式重新提交。 */
  async function retry(assistantId: string): Promise<void> {
    const index = messages.value.findIndex((item) => item.id === assistantId)
    if (index < 0) return
    const userMessage = [...messages.value.slice(0, index)]
      .reverse()
      .find((item) => item.role === 'user')
    if (!userMessage) return
    detach()
    messages.value.splice(index, 1)
    await submit(userMessage.content, userMessage.requestedMode, { pushUser: false })
  }

  /** 页面刷新后若仍有 streaming 消息，按持久化 seq 续订。 */
  function resume(): void {
    if (resumed) return
    resumed = true
    const pending = [...messages.value]
      .reverse()
      .find((item) => item.role === 'assistant' && item.status === 'streaming')
    if (!pending) return
    if (pending.id.startsWith('pending-')) {
      pending.status = 'failed'
      pending.error = { code: 'not_submitted', message: '提交未完成，请重试' }
      persist()
      return
    }
    attach(pending, pending.lastSeq)
  }

  function newSession(): void {
    detach()
    sessionId.value = null
    sessionTitle.value = '新对话'
    messages.value = []
    persist()
  }

  return {
    sessionId,
    sessionTitle,
    messages,
    lastAssistant,
    currentPhase,
    isStreaming,
    activeMessage,
    lastEventAt,
    sessions,
    sessionsLoading,
    sessionsError,
    switchingSession,
    send,
    stop,
    retry,
    resume,
    loadSessions,
    openSession,
    deleteSession,
    newSession,
    persist,
  }
})
