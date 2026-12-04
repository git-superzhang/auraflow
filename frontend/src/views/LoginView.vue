<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NInput, useMessage } from 'naive-ui'
import { useRoute, useRouter } from 'vue-router'

import AppIcon from '@/components/AppIcon.vue'
import { describeError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()
const messageApi = useMessage()

const username = ref('')
const password = ref('')
const error = ref('')

const highlights = [
  '本地模型直答，按需联网核对后仅召回 Top 2~3 片段',
  'SSE 实时事件流，断线按 seq 自动恢复',
  '任务中心支持取消、重试与基于 checkpoint 恢复',
]

async function submit(): Promise<void> {
  if (!username.value.trim() || !password.value) {
    error.value = '请输入用户名与密码'
    return
  }
  error.value = ''
  try {
    await auth.login(username.value, password.value)
    messageApi.success('登录成功')
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/chat'
    await router.replace(redirect)
  } catch (err) {
    error.value = describeError(err)
  }
}
</script>

<template>
  <div class="flex min-h-screen bg-slate-50">
    <aside
      class="relative hidden w-[46%] flex-col justify-between overflow-hidden bg-ink-950 p-12 text-white lg:flex"
    >
      <div class="pointer-events-none absolute -left-24 -top-24 h-80 w-80 rounded-full bg-indigo-600/25 blur-3xl" />
      <div class="pointer-events-none absolute bottom-0 right-0 h-80 w-80 rounded-full bg-violet-600/20 blur-3xl" />

      <div class="relative flex items-center gap-3">
        <div
          class="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 to-violet-500 text-sm font-bold"
        >
          AF
        </div>
        <div class="leading-tight">
          <p class="text-base font-semibold">AuraFlow</p>
          <p class="text-[10px] uppercase tracking-[0.2em] text-slate-400">Local Workspace</p>
        </div>
      </div>

      <div class="relative">
        <h1 class="text-3xl font-semibold leading-tight">
          本地优先的<br />智能工作台
        </h1>
        <p class="mt-3 max-w-sm text-sm leading-6 text-slate-400">
          通用对话、Agent 能力、任务运行时与知识库检索，统一在一个轻量界面中完成。
        </p>
        <ul class="mt-8 space-y-3">
          <li v-for="item in highlights" :key="item" class="flex items-start gap-2.5 text-sm text-slate-300">
            <span class="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-white/10 text-indigo-300">
              <AppIcon name="check" :size="12" />
            </span>
            <span class="leading-6">{{ item }}</span>
          </li>
        </ul>
      </div>

      <p class="relative text-[11px] text-slate-500">
        AuraFlow v0.1 · 单进程部署 · 数据留存本地 SQLite
      </p>
    </aside>

    <main class="flex flex-1 items-center justify-center px-6 py-12">
      <div class="w-full max-w-sm">
        <div class="mb-8 flex items-center gap-2.5 lg:hidden">
          <div
            class="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-violet-500 text-xs font-bold text-white"
          >
            AF
          </div>
          <p class="text-base font-semibold text-slate-900">AuraFlow</p>
        </div>

        <h2 class="text-xl font-semibold text-slate-900">登录工作台</h2>
        <p class="mt-1 text-sm text-slate-500">使用部署时配置的管理员账号</p>

        <form class="mt-7 space-y-4" @submit.prevent="submit">
          <div>
            <label class="field-label" for="username">用户名</label>
            <NInput
              id="username"
              v-model:value="username"
              size="large"
              placeholder="admin"
              :input-props="{ autocomplete: 'username' }"
            />
          </div>
          <div>
            <label class="field-label" for="password">密码</label>
            <NInput
              id="password"
              v-model:value="password"
              type="password"
              size="large"
              placeholder="请输入密码"
              show-password-on="click"
              :input-props="{ autocomplete: 'current-password' }"
            />
          </div>

          <div
            v-if="error"
            class="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
          >
            {{ error }}
          </div>

          <NButton type="primary" size="large" block attr-type="submit" :loading="auth.loading">
            登录
          </NButton>
        </form>

        <p class="mt-6 text-center text-[11px] leading-5 text-slate-400">
          未配置账号？请在 backend/.env 中设置
          <code class="rounded bg-slate-100 px-1 py-0.5">AURAFLOW_ADMIN_USERNAME</code>
          与
          <code class="rounded bg-slate-100 px-1 py-0.5">AURAFLOW_ADMIN_PASSWORD_HASH</code>
        </p>
      </div>
    </main>
  </div>
</template>
