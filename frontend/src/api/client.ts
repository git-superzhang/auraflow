/**
 * REST 客户端封装（docs/04-接口/API.md）：
 * - 注入 Authorization / X-Request-Id
 * - 写端点支持 Idempotency-Key
 * - 401 时用 refresh_token 换发一次并重放请求
 * - 统一把契约错误体转为 ApiRequestError
 */
import axios, {
  AxiosError,
  type AxiosRequestConfig,
  type InternalAxiosRequestConfig,
} from 'axios'

import type { TokenResponse } from './types'

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? '/api').replace(/\/$/, '')

/** 拼接后端路径；SSE 也复用它以保证同源。 */
export function apiPath(path: string): string {
  return `${API_BASE}${path.startsWith('/') ? path : `/${path}`}`
}

/** 生成 UUID4 hex，作为 X-Request-Id（契约 §2.3）。 */
export function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID().replace(/-/g, '')
  }
  return Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join('')
}

/** 生成幂等键（契约 §2.4）。 */
export function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now().toString(16)}-${newRequestId().slice(0, 16)}`
}

export class ApiRequestError extends Error {
  readonly code: string
  readonly status: number
  readonly requestId: string
  readonly details: unknown

  constructor(input: {
    code: string
    message: string
    status: number
    requestId?: string
    details?: unknown
  }) {
    super(input.message)
    this.name = 'ApiRequestError'
    this.code = input.code
    this.status = input.status
    this.requestId = input.requestId ?? ''
    this.details = input.details ?? null
  }
}

interface AuthBridge {
  getToken: () => string | null
  refresh: () => Promise<string | null>
  onUnauthorized: () => void
}

const bridge: AuthBridge = {
  getToken: () => null,
  refresh: async () => null,
  onUnauthorized: () => undefined,
}

/** 由 auth store 在应用启动时注入，避免 client 与 store 循环依赖。 */
export function configureAuth(next: Partial<AuthBridge>): void {
  Object.assign(bridge, next)
}

const http = axios.create({
  baseURL: API_BASE,
  timeout: 30_000,
})

http.interceptors.request.use((config) => {
  const token = bridge.getToken()
  if (token) {
    config.headers.set('Authorization', `Bearer ${token}`)
  }
  config.headers.set('X-Request-Id', newRequestId())
  config.headers.set('Accept', 'application/json')
  return config
})

interface RetriableConfig extends InternalAxiosRequestConfig {
  _retried?: boolean
}

let refreshing: Promise<string | null> | null = null

function isAuthEndpoint(url?: string): boolean {
  return Boolean(url && (url.includes('/auth/login') || url.includes('/auth/refresh')))
}

http.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    const config = error.config as RetriableConfig | undefined
    const status = error.response?.status ?? 0

    if (status === 401 && config && !config._retried && !isAuthEndpoint(config.url)) {
      config._retried = true
      refreshing = refreshing ?? bridge.refresh().finally(() => {
        refreshing = null
      })
      const token = await refreshing
      if (token) {
        config.headers.set('Authorization', `Bearer ${token}`)
        return http.request(config)
      }
      bridge.onUnauthorized()
    }

    throw toApiError(error)
  },
)

function normalizeErrorBody(data: unknown): {
  code?: string
  message?: string
  request_id?: string
  details?: unknown
} {
  if (data && typeof data === 'object') {
    const body = data as Record<string, unknown>
    const nested = body.error
    if (nested && typeof nested === 'object') {
      const error = nested as Record<string, unknown>
      return {
        code: typeof error.code === 'string' ? error.code : undefined,
        message: typeof error.message === 'string' ? error.message : undefined,
        request_id: typeof error.request_id === 'string' ? error.request_id : undefined,
        details: error.details,
      }
    }
    // FastAPI 原生校验错误兜底
    if (typeof body.detail === 'string') {
      return { message: body.detail }
    }
  }
  return {}
}

function fallbackCode(status: number): string {
  switch (status) {
    case 400:
      return 'validation_error'
    case 401:
      return 'unauthorized'
    case 404:
      return 'not_found'
    case 409:
      return 'conflict'
    case 429:
      return 'rate_limited'
    default:
      return status >= 500 ? 'internal_error' : 'request_failed'
  }
}

export function toApiError(error: AxiosError): ApiRequestError {
  if (error.code === 'ECONNABORTED') {
    return new ApiRequestError({ code: 'timeout', message: '请求超时，请稍后重试', status: 0 })
  }
  if (!error.response) {
    return new ApiRequestError({
      code: 'network_error',
      message: '无法连接后端服务，请检查服务是否运行',
      status: 0,
    })
  }
  const status = error.response.status
  const body = normalizeErrorBody(error.response.data)
  const headerRequestId = error.response.headers['x-request-id']
  return new ApiRequestError({
    code: body.code ?? fallbackCode(status),
    message: body.message ?? `请求失败（HTTP ${status}）`,
    status,
    requestId: body.request_id ?? (typeof headerRequestId === 'string' ? headerRequestId : ''),
    details: body.details,
  })
}

/** 把任意异常转为可展示文案。 */
export function describeError(error: unknown): string {
  if (error instanceof ApiRequestError) {
    return error.requestId ? `${error.message}（request_id: ${error.requestId}）` : error.message
  }
  if (error instanceof Error) return error.message
  return '未知错误'
}

export async function apiGet<T>(url: string, params?: Record<string, unknown>): Promise<T> {
  const response = await http.get<T>(url, { params })
  return response.data
}

export interface RequestOptions {
  idempotencyKey?: string
  config?: AxiosRequestConfig
}

export async function apiPost<T>(
  url: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<T> {
  const config: AxiosRequestConfig = { ...options.config }
  if (options.idempotencyKey) {
    config.headers = { ...(config.headers ?? {}), 'Idempotency-Key': options.idempotencyKey }
  }
  const response = await http.post<T>(url, body, config)
  return response.data
}

export async function apiPut<T>(
  url: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<T> {
  const response = await http.put<T>(url, body, options.config ?? {})
  return response.data
}

export async function apiPatch<T>(
  url: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<T> {
  const response = await http.patch<T>(url, body, options.config ?? {})
  return response.data
}

export async function apiDelete<T>(url: string): Promise<T> {
  const response = await http.delete<T>(url)
  return response.data
}

export async function apiUpload<T>(url: string, form: FormData): Promise<T> {
  const response = await http.post<T>(url, form, {
    timeout: 120_000,
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return response.data
}

/** 带 Authorization 下载二进制文件（产物导出等）。 */
export async function apiDownload(url: string, filename: string): Promise<void> {
  const response = await http.get<Blob>(url, { responseType: 'blob' })
  const objectUrl = URL.createObjectURL(response.data)
  const anchor = document.createElement('a')
  anchor.href = objectUrl
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(objectUrl)
}

/** 认证相关请求使用裸实例，避免 401 刷新逻辑递归。 */
const authHttp = axios.create({ baseURL: API_BASE, timeout: 15_000 })

export async function loginRequest(username: string, password: string): Promise<TokenResponse> {
  try {
    const response = await authHttp.post<TokenResponse>('/auth/login', { username, password })
    return response.data
  } catch (error) {
    throw toApiError(error as AxiosError)
  }
}

export async function refreshRequest(refreshToken: string): Promise<TokenResponse> {
  try {
    const response = await authHttp.post<TokenResponse>('/auth/refresh', {
      refresh_token: refreshToken,
    })
    return response.data
  } catch (error) {
    throw toApiError(error as AxiosError)
  }
}
