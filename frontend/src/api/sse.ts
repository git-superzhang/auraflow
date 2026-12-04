/**
 * SSE 客户端（docs/04-接口/API.md §9、§10、docs/02-架构/前端架构.md §7）。
 *
 * 说明：后端 SSE 端点要求 Authorization: Bearer <token>，而原生 EventSource
 * 无法自定义请求头，因此这里用 fetch + ReadableStream 实现同等能力：
 * - 断线后指数退避重连，并携带 Last-Event-ID: <last_seq>
 * - 严格按 seq 递增处理事件，重复/乱序事件直接丢弃（幂等）
 * - 收到终态事件（run_completed / error）后关闭连接
 */

export type SseStatus = 'connecting' | 'open' | 'reconnecting' | 'closed' | 'failed'

export interface SseClientOptions {
  /** 相对路径，例如 /api/chat/messages/{id}/events */
  url: string
  getToken: () => string | null
  onEvent: (event: string, payload: Record<string, unknown>, seq: number) => void
  onStatus?: (status: SseStatus, detail?: string) => void
  /** 收到即视为终态并关闭流，默认 run_completed / error */
  terminalEvents?: string[]
  /** 断线恢复起始 seq（页面刷新恢复时使用） */
  initialSeq?: number
  /** 最大重连次数，默认 8 次 */
  maxRetries?: number
  /** 401 时尝试刷新 token；返回新 token 则重新连接 */
  onUnauthorized?: () => Promise<string | null>
}

const DEFAULT_TERMINAL = ['run_completed', 'error']
const BASE_DELAY_MS = 1_000
const MAX_DELAY_MS = 15_000

export class SseClient {
  private readonly options: SseClientOptions
  private readonly terminalEvents: string[]
  private readonly maxRetries: number

  private controller: AbortController | null = null
  private retryTimer: ReturnType<typeof setTimeout> | null = null
  private attempt = 0
  private authRetried = false
  private stopped = false
  private terminal = false
  private currentSeq: number

  constructor(options: SseClientOptions) {
    this.options = options
    this.terminalEvents = options.terminalEvents ?? DEFAULT_TERMINAL
    this.maxRetries = options.maxRetries ?? 8
    this.currentSeq = Math.max(options.initialSeq ?? 0, 0)
  }

  get lastSeq(): number {
    return this.currentSeq
  }

  start(): void {
    if (this.stopped) return
    void this.open()
  }

  /** 主动关闭（用户停止 / 切换会话）。 */
  close(): void {
    this.stopped = true
    this.clearTimer()
    this.controller?.abort()
    this.controller = null
    this.options.onStatus?.('closed')
  }

  /** 内部：收到终态事件后收尾。 */
  private finish(): void {
    this.terminal = true
    this.clearTimer()
    this.controller?.abort()
    this.controller = null
    this.options.onStatus?.('closed')
  }

  private clearTimer(): void {
    if (this.retryTimer) {
      clearTimeout(this.retryTimer)
      this.retryTimer = null
    }
  }

  private async open(): Promise<void> {
    if (this.stopped || this.terminal) return

    this.controller = new AbortController()
    const headers: Record<string, string> = {
      Accept: 'text/event-stream',
      'Cache-Control': 'no-cache',
    }
    const token = this.options.getToken()
    if (token) headers.Authorization = `Bearer ${token}`
    if (this.currentSeq > 0) headers['Last-Event-ID'] = String(this.currentSeq)

    this.options.onStatus?.(this.attempt === 0 ? 'connecting' : 'reconnecting')

    let response: Response
    try {
      response = await fetch(this.options.url, {
        method: 'GET',
        headers,
        signal: this.controller.signal,
        cache: 'no-store',
      })
    } catch {
      if (this.stopped || this.terminal) return
      this.scheduleReconnect('network_error')
      return
    }

    if (response.status === 401 && this.options.onUnauthorized && !this.authRetried) {
      this.authRetried = true
      const refreshed = await this.options.onUnauthorized()
      if (refreshed) {
        this.controller = null
        return this.open()
      }
      this.fail('unauthorized')
      return
    }

    if (!response.ok || !response.body) {
      // 4xx（除 429）视为不可恢复；5xx / 429 重连
      const retryable = response.status === 429 || response.status >= 500
      if (!retryable) {
        this.fail(`http_${response.status}`)
        return
      }
      this.scheduleReconnect(`http_${response.status}`)
      return
    }

    this.attempt = 0
    this.options.onStatus?.('open')
    try {
      await this.readStream(response.body)
    } catch {
      // 读取中断：若未终态则走重连
    }

    if (this.stopped || this.terminal) return
    this.scheduleReconnect('stream_closed')
  }

  private async readStream(body: ReadableStream<Uint8Array>): Promise<void> {
    const reader = body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''

    try {
      while (!this.stopped && !this.terminal) {
        const { value, done } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        buffer = this.consumeFrames(buffer)
      }
      buffer += decoder.decode()
      if (buffer.trim()) this.consumeBlock(buffer)
    } finally {
      try {
        await reader.cancel()
      } catch {
        // 忽略取消失败
      }
    }
  }

  /** 按空行切分 SSE 帧，返回未闭合的剩余 buffer。 */
  private consumeFrames(buffer: string): string {
    const normalized = buffer.replace(/\r\n/g, '\n')
    const frames = normalized.split('\n\n')
    const remainder = frames.pop() ?? ''
    for (const frame of frames) {
      if (this.stopped || this.terminal) break
      this.consumeBlock(frame)
    }
    return remainder
  }

  private consumeBlock(block: string): void {
    if (!block.trim()) return

    let eventName = 'message'
    let id: string | null = null
    const dataLines: string[] = []

    for (const rawLine of block.split('\n')) {
      if (!rawLine || rawLine.startsWith(':')) continue // 注释/心跳
      const colon = rawLine.indexOf(':')
      const field = colon === -1 ? rawLine : rawLine.slice(0, colon)
      let value = colon === -1 ? '' : rawLine.slice(colon + 1)
      if (value.startsWith(' ')) value = value.slice(1)

      if (field === 'event') eventName = value
      else if (field === 'id') id = value
      else if (field === 'data') dataLines.push(value)
    }

    if (dataLines.length === 0 && eventName === 'message') return

    let payload: Record<string, unknown>
    try {
      const parsed: unknown = JSON.parse(dataLines.join('\n'))
      if (!parsed || typeof parsed !== 'object') return
      payload = parsed as Record<string, unknown>
    } catch {
      return
    }

    const fromBody = Number(payload.seq)
    const fromId = id !== null ? Number(id) : Number.NaN
    const seq = Number.isFinite(fromBody)
      ? fromBody
      : Number.isFinite(fromId)
        ? fromId
        : this.currentSeq + 1

    // 严格顺序：seq 必须递增，重复/乱序一律丢弃
    if (!Number.isFinite(seq) || seq <= this.currentSeq) return
    this.currentSeq = seq

    if (this.terminalEvents.includes(eventName)) {
      this.terminal = true
    }
    this.options.onEvent(eventName, payload, seq)

    if (this.terminal) {
      this.finish()
    }
  }

  private scheduleReconnect(reason: string): void {
    if (this.stopped || this.terminal) return

    if (this.attempt >= this.maxRetries) {
      this.fail(`retry_exhausted:${reason}`)
      return
    }

    const delay = Math.min(BASE_DELAY_MS * 2 ** this.attempt, MAX_DELAY_MS)
    this.attempt += 1
    this.options.onStatus?.('reconnecting', reason)
    this.clearTimer()
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null
      this.controller = null
      void this.open()
    }, delay)
  }

  private fail(reason: string): void {
    this.stopped = true
    this.clearTimer()
    this.controller?.abort()
    this.controller = null
    this.options.onStatus?.('failed', reason)
  }
}
