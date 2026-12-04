/**
 * 登录态 store（docs/02-架构/前端架构.md §5）。
 * token 同时存于 Pinia 与 localStorage；401 时供 client 调用 refreshAccess 自动续期。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { loginRequest, refreshRequest } from '@/api/client'
import type { TokenResponse } from '@/api/types'

const STORAGE_KEY = 'auraflow.auth.v1'

interface StoredAuth {
  accessToken: string
  refreshToken: string
}

function readStorage(): StoredAuth | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<StoredAuth>
    if (typeof parsed.accessToken !== 'string' || typeof parsed.refreshToken !== 'string') {
      return null
    }
    return { accessToken: parsed.accessToken, refreshToken: parsed.refreshToken }
  } catch {
    return null
  }
}

function decodePayload(token: string | null): Record<string, unknown> | null {
  if (!token) return null
  try {
    const segment = token.split('.')[1]
    if (!segment) return null
    const base64 = segment.replace(/-/g, '+').replace(/_/g, '/')
    const padded = base64 + '='.repeat((4 - (base64.length % 4)) % 4)
    const binary = atob(padded)
    const bytes = Array.from(binary, (char) => `%${char.charCodeAt(0).toString(16).padStart(2, '0')}`)
    return JSON.parse(decodeURIComponent(bytes.join(''))) as Record<string, unknown>
  } catch {
    return null
  }
}

function usernameFromToken(token: string | null): string {
  const payload = decodePayload(token)
  return typeof payload?.username === 'string' ? payload.username : ''
}

export const useAuthStore = defineStore('auth', () => {
  const stored = readStorage()
  const accessToken = ref<string | null>(stored?.accessToken ?? null)
  const refreshToken = ref<string | null>(stored?.refreshToken ?? null)
  const username = ref<string>(usernameFromToken(stored?.accessToken ?? null))
  const loading = ref(false)

  const isAuthenticated = computed(() => Boolean(accessToken.value))

  let pendingRefresh: Promise<string | null> | null = null

  function persist(): void {
    try {
      if (accessToken.value && refreshToken.value) {
        localStorage.setItem(
          STORAGE_KEY,
          JSON.stringify({ accessToken: accessToken.value, refreshToken: refreshToken.value }),
        )
      } else {
        localStorage.removeItem(STORAGE_KEY)
      }
    } catch {
      // localStorage 不可用时仅保留内存态
    }
  }

  function applyTokens(tokens: TokenResponse): void {
    accessToken.value = tokens.access_token
    refreshToken.value = tokens.refresh_token
    username.value = usernameFromToken(tokens.access_token)
    persist()
  }

  async function login(user: string, password: string): Promise<void> {
    loading.value = true
    try {
      const tokens = await loginRequest(user.trim(), password)
      applyTokens(tokens)
    } finally {
      loading.value = false
    }
  }

  /** 用 refresh_token 续期；失败即登出（返回 null）。 */
  function refreshAccess(): Promise<string | null> {
    if (!refreshToken.value) return Promise.resolve(null)
    if (pendingRefresh) return pendingRefresh
    pendingRefresh = (async () => {
      try {
        const tokens = await refreshRequest(refreshToken.value as string)
        applyTokens(tokens)
        return tokens.access_token
      } catch {
        logout()
        return null
      } finally {
        pendingRefresh = null
      }
    })()
    return pendingRefresh
  }

  function logout(): void {
    accessToken.value = null
    refreshToken.value = null
    username.value = ''
    persist()
  }

  return {
    accessToken,
    refreshToken,
    username,
    loading,
    isAuthenticated,
    login,
    refreshAccess,
    logout,
  }
})
