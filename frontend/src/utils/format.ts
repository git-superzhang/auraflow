export type Tone = 'emerald' | 'sky' | 'rose' | 'amber' | 'slate' | 'indigo' | 'violet'

const TONE_CLASS: Record<Tone, string> = {
  emerald: 'border-emerald-200 bg-emerald-50 text-emerald-700',
  sky: 'border-sky-200 bg-sky-50 text-sky-700',
  rose: 'border-rose-200 bg-rose-50 text-rose-700',
  amber: 'border-amber-200 bg-amber-50 text-amber-700',
  slate: 'border-slate-200 bg-slate-100 text-slate-600',
  indigo: 'border-indigo-200 bg-indigo-50 text-indigo-700',
  violet: 'border-violet-200 bg-violet-50 text-violet-700',
}

const DOT_CLASS: Record<Tone, string> = {
  emerald: 'bg-emerald-500',
  sky: 'bg-sky-500',
  rose: 'bg-rose-500',
  amber: 'bg-amber-500',
  slate: 'bg-slate-400',
  indigo: 'bg-indigo-500',
  violet: 'bg-violet-500',
}

export function toneClass(tone: Tone): string {
  return TONE_CLASS[tone]
}

export function toneDot(tone: Tone): string {
  return DOT_CLASS[tone]
}

export function statusTone(status: string): Tone {
  switch (status) {
    case 'succeeded':
    case 'completed':
    case 'done':
    case 'ready':
      return 'emerald'
    case 'running':
    case 'parsing':
    case 'streaming':
      return 'sky'
    case 'failed':
      return 'rose'
    case 'cancelled':
      return 'amber'
    case 'queued':
    case 'uploaded':
    case 'pending':
      return 'indigo'
    case 'scheduled':
      return 'violet'
    default:
      return 'slate'
  }
}

export function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    scheduled: '已定时',
    queued: '排队中',
    pending: '待处理',
    done: '完成',
    skipped: '跳过',
    running: '运行中',
    succeeded: '成功',
    completed: '完成',
    failed: '失败',
    cancelled: '已取消',
    uploaded: '已上传',
    parsing: '解析中',
    ready: '就绪',
    streaming: '流式中',
  }
  return labels[status] ?? status
}

export function tierLabel(tier: string): string {
  const labels: Record<string, string> = {
    interactive: '交互',
    background: '后台',
    scheduled: '一次性定时',
  }
  return labels[tier] ?? tier
}

export function formatDateTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

export function formatDuration(ms?: number | null): string {
  if (typeof ms !== 'number' || Number.isNaN(ms)) return '—'
  if (ms < 1000) return `${Math.round(ms)}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

export function formatUptime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '—'
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  if (days > 0) return `${days} 天 ${hours} 小时`
  if (hours > 0) return `${hours} 小时 ${minutes} 分`
  return `${minutes} 分`
}

export function shortId(value: string, length = 8): string {
  if (!value) return '—'
  return value.length <= length ? value : `${value.slice(0, length)}…`
}
